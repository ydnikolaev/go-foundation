package testdb

// Liveness: who may drop a database.
//
// Test processes of one checkout share one server and, for one package and test, one database name. A drop of a
// database that another live process uses ends that process's sessions (SQLSTATE 57P01) and the next connect finds no
// database (3D000). So a drop is allowed only on the word of a lock, never on a name or an age.
//
// Every process holds one session advisory lock per database or template it uses, for as long as it uses it, on one
// dedicated connection. Postgres releases a session-level advisory lock when its session ends, so a killed process
// stops holding its locks with no cleanup. Anything that wants to drop a database it does not own first takes the same
// lock with pg_try_advisory_lock on a session of its own: a held lock means a live owner and the database stays; a
// free lock means no owner, and only then is DROP DATABASE ... WITH (FORCE) safe, because there is no session worth
// protecting.
//
// pg_try_advisory_lock: https://www.postgresql.org/docs/current/functions-admin.html#FUNCTIONS-ADVISORY-LOCKS
// (pg_advisory_lock_shared: "Obtains a shared session-level advisory lock"; "a shared lock does not conflict with other
// shared locks on the same resource, only with exclusive locks": the way many processes use one template)
// ("Obtains an exclusive session-level advisory lock if available. It will either obtain the lock immediately and
// return true, or return false without waiting"; "If a session already holds a given advisory lock, additional
// requests by it will always succeed"; "A lock held at session level is held until explicitly released or the session
// ends"). The re-entry rule is why a sweep never runs on the owner's connection.
//
// DROP DATABASE ... WITH (FORCE): https://www.postgresql.org/docs/current/sql-dropdatabase.html ("attempts to
// terminate all existing connections to the target database"): the source of the 57P01 a live test sees. Advisory
// locks are per database of the session, so every process must reach the server through the same admin database
// (TESTDB_URL), as the template build lock already requires.

import (
	"context"
	"database/sql"
	"fmt"
	"strconv"
	"sync"
)

const (
	// maxSlots bounds how many live processes may run one test of one package at once, each in a database of its own.
	maxSlots = 256

	dbLockKind  = "testdb-db"  // a test database
	useLockKind = "testdb-use" // a template in use
)

// lockExpr is the bigint SQL expression of the advisory-lock key of a thing of one kind.
func lockExpr(kind, name string) string {
	return "hashtextextended(" + literal(kind+":"+name) + ", 0)"
}

// lockSession is the process's dedicated connection and the keys it holds on it. It is taken out of the admin pool for
// the life of the process and never closed: closing it is how its locks end, and the process ends first.
type lockSession struct {
	mu   sync.Mutex
	conn *sql.Conn
	held map[string]bool // lockExpr -> held by this process
}

var (
	sessionsMu sync.Mutex
	sessions   = map[*sql.DB]*lockSession{}
)

// sessionOf returns the process's lock session on admin, opened on first use.
func sessionOf(ctx context.Context, admin *sql.DB) (*lockSession, error) {
	sessionsMu.Lock()
	defer sessionsMu.Unlock()
	if s, ok := sessions[admin]; ok {
		return s, nil
	}
	conn, err := admin.Conn(ctx)
	if err != nil {
		return nil, fmt.Errorf("lock session: %w", err)
	}
	s := &lockSession{conn: conn, held: map[string]bool{}}
	sessions[admin] = s
	return s, nil
}

// tryHold takes the lock of (kind, name) for this process and reports whether it did. False means another live process
// holds it, or this one already does: the session would re-enter its own lock, so the process remembers its keys.
func (s *lockSession) tryHold(ctx context.Context, kind, name string) (bool, error) {
	key := lockExpr(kind, name)
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.held[key] {
		return false, nil
	}
	var ok bool
	if err := s.conn.QueryRowContext(ctx, "SELECT pg_try_advisory_lock("+key+")").Scan(&ok); err != nil {
		return false, fmt.Errorf("lock %s: %w", name, err)
	}
	if ok {
		s.held[key] = true
	}
	return ok, nil
}

// holdShared takes the shared lock of (kind, name) for this process, waiting out an exclusive holder (a prune that is
// dropping the template right now). Shared locks do not conflict with each other, so every process that uses one
// template holds it at once; only an exclusive try-lock, a prune's, fails against them. The caller takes it before it
// builds or uses the thing, so a prune can never drop it in between.
func (s *lockSession) holdShared(ctx context.Context, kind, name string) error {
	key := lockExpr(kind, name)
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.held[key] {
		return nil
	}
	if _, err := s.conn.ExecContext(ctx, "SELECT pg_advisory_lock_shared("+key+")"); err != nil {
		return fmt.Errorf("lock %s: %w", name, err)
	}
	s.held[key] = true
	return nil
}

// release lets go of the exclusive lock of (kind, name). A failure is ignored: the lock ends with the session anyway.
func (s *lockSession) release(ctx context.Context, kind, name string) {
	key := lockExpr(kind, name)
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.held[key] {
		return
	}
	delete(s.held, key)
	_, _ = s.conn.ExecContext(ctx, "SELECT pg_advisory_unlock("+key+")")
}

// claimDatabase picks the database of one New call and holds its lock before the database exists, so a sweep that
// lists it finds it held. Slot 0 is the plain name of v0.1.0: when no live process holds it, whatever sits there is a
// leftover of a dead run and is replaced. When a live process holds it (the same test of the same package running in
// two processes at once), the next slot is tried, so the two never share a database.
func claimDatabase(ctx context.Context, s *lockSession, ns, pkg, test string, n int) (string, error) {
	for slot := range maxSlots {
		name := testNameSlot(ns, pkg, test, n, slot)
		ok, err := s.tryHold(ctx, dbLockKind, name)
		if err != nil {
			return "", err
		}
		if ok {
			return name, nil
		}
	}
	return "", fmt.Errorf("all %d databases of this test are held by live processes", maxSlots)
}

// dropIfUnowned drops database name when no live process holds the lock of (kind, name), and reports whether it did.
// It runs on conn, a session of its own: never the process's lock session, which would re-enter the process's own
// locks. force is for databases whose owner, being dead, leaves nothing to protect; a template drop leaves it off, so a
// stray session keeps the template.
func dropIfUnowned(ctx context.Context, conn *sql.Conn, kind, name string, force bool) bool {
	key := lockExpr(kind, name)
	var ok bool
	if err := conn.QueryRowContext(ctx, "SELECT pg_try_advisory_lock("+key+")").Scan(&ok); err != nil || !ok {
		return false
	}
	defer func() { _, _ = conn.ExecContext(context.WithoutCancel(ctx), "SELECT pg_advisory_unlock("+key+")") }()
	stmt := "DROP DATABASE IF EXISTS " + quote(name)
	if force {
		stmt += " WITH (FORCE)"
	}
	_, err := conn.ExecContext(ctx, stmt)
	return err == nil
}

var (
	sweptMu sync.Mutex
	swept   = map[string]bool{} // admin DSN + scope prefix -> swept by this process
)

// sweepDead drops the test databases of this checkout (the t_<scope>_ prefix) whose owner is gone, once per process.
// It is best effort: a database it cannot drop stays for the next run.
func sweepDead(ctx context.Context, admin *sql.DB, raw, scopeHex string) {
	prefix := testPrefix + scopeHex + "_"
	sweptMu.Lock()
	done := swept[raw+"\x00"+prefix]
	swept[raw+"\x00"+prefix] = true
	sweptMu.Unlock()
	if !done {
		sweepPrefix(ctx, admin, prefix)
	}
}

// sweepPrefix drops every database whose name starts with prefix and whose lock no live process holds.
func sweepPrefix(ctx context.Context, admin *sql.DB, prefix string) {
	conn, err := admin.Conn(ctx)
	if err != nil {
		return
	}
	defer func() { _ = conn.Close() }()
	rows, err := conn.QueryContext(ctx,
		"SELECT datname FROM pg_database WHERE left(datname, "+strconv.Itoa(len(prefix))+") = "+literal(prefix))
	if err != nil {
		return
	}
	var names []string
	for rows.Next() {
		var n string
		if rows.Scan(&n) == nil {
			names = append(names, n)
		}
	}
	_ = rows.Close()
	for _, n := range names {
		dropIfUnowned(ctx, conn, dbLockKind, n, true)
	}
}
