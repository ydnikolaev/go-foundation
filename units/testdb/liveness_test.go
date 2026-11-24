package testdb

// size: medium: the Postgres tests need a server named by TESTDB_URL; each is an announced skip without one.
//
// A "process" here is an admin handle of its own: its lock session is its own Postgres session, which is all another
// test binary would be to the server. create reaches a second handle through a DSN that differs only in an
// application_name, because adminDB caches one handle per DSN.

import (
	"context"
	"database/sql"
	"net/url"
	"os"
	"sync/atomic"
	"testing"
	"time"
)

// asProcess is raw tagged so that adminDB opens a second handle on it.
func asProcess(t testing.TB, raw, who string) string {
	t.Helper()
	if !isURL(raw) {
		return raw + " application_name=" + who
	}
	u, err := url.Parse(raw)
	if err != nil {
		t.Fatal(err)
	}
	q := u.Query()
	q.Set("application_name", who)
	u.RawQuery = q.Encode()
	return u.String()
}

func envAs(dir, raw string) env {
	return env{
		short: testing.Short,
		getenv: func(k string) string {
			if k == envURL {
				return raw
			}
			return os.Getenv(k)
		},
		getwd: func() (string, error) { return dir, nil },
	}
}

// liveConn is a connection to dsn pinned to one session, and that session's pid.
func liveConn(t testing.TB, dsn string) (*sql.Conn, string) {
	t.Helper()
	db := openDB(t, dsn)
	conn, err := db.Conn(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	var pid string
	if err := conn.QueryRowContext(context.Background(), "SELECT pg_backend_pid()").Scan(&pid); err != nil {
		t.Fatal(err)
	}
	return conn, pid
}

// stillServing fails t unless conn is the session it was (same pid) and still answers.
func stillServing(t testing.TB, conn *sql.Conn, pid, what string) {
	t.Helper()
	var got string
	if err := conn.QueryRowContext(context.Background(), "SELECT pg_backend_pid()").Scan(&got); err != nil {
		t.Errorf("%s: the live owner's connection was ended: %v", what, err)
		return
	}
	if got != pid {
		t.Errorf("%s: pid %s, want %s", what, got, pid)
	}
}

func TestLiveness_NamesBySlot(t *testing.T) {
	t.Parallel()
	if got, want := testNameSlot("0123abcd", "/p", "TestX", 0, 0), testName("0123abcd", "/p", "TestX", 0); got != want {
		t.Errorf("slot 0 = %s, want testName %s", got, want)
	}
	seen := map[string]int{}
	for n := range 3 {
		for slot := range 4 {
			name := testNameSlot("0123abcd", "/p", "TestX", n, slot)
			if len(name) > maxName {
				t.Errorf("%s is %d bytes, max %d", name, len(name), maxName)
			}
			if prev, dup := seen[name]; dup {
				t.Errorf("call %d slot %d has the name of entry %d", n, slot, prev)
			}
			seen[name] = n*10 + slot
		}
	}
}

// The defect of FB-1379: the same test of the same package in two live processes had one database name, and the
// second process's clone (and the first's cleanup) force-dropped the database the other was using.
func TestLiveness_SameTestInTwoProcessesNeverShareADatabase(t *testing.T) {
	raw := adminURL(t)
	admin := openDB(t, raw)
	dir := checkout(t)
	var built atomic.Int64
	cfg := seedConfig(nonce(t), &built)
	d, _ := digest(cfg.Migrations)
	dropAtEnd(t, admin, templateName(dir, d))

	dsnA := create(t, cfg, envAs(dir, asProcess(t, raw, "proc-a")))
	connA, pidA := liveConn(t, dsnA)

	calls.Delete(dir + "\x00" + t.Name()) // process B counts this test's New calls from 0, as its own binary would
	dsnB := create(t, cfg, envAs(dir, asProcess(t, raw, "proc-b")))

	if a, b := dbName(t, dsnA), dbName(t, dsnB); a == b {
		t.Fatalf("both processes got database %s", a)
	}
	stillServing(t, connA, pidA, "after B cloned its database")
	var rows string
	if err := connA.QueryRowContext(context.Background(), "SELECT count(*) FROM seed").Scan(&rows); err != nil || rows != "1" {
		t.Errorf("A's database lost its seed: rows %q, err %v", rows, err)
	}
	if got := scalar(t, openDB(t, dsnB), "SELECT count(*) FROM seed"); got != "1" {
		t.Errorf("B's database: rows %s, want the seed", got)
	}
}

// A sweep of process B leaves the database process A holds, without ending A's session, and drops the databases whose
// owner is gone: one nobody ever held, and one whose owner was killed.
func TestLiveness_SweepSparesALiveOwnerAndDropsADeadOne(t *testing.T) {
	raw := adminURL(t)
	admin := openDB(t, raw)
	dir := checkout(t)
	var built atomic.Int64
	cfg := seedConfig(nonce(t), &built)
	d, _ := digest(cfg.Migrations)
	dropAtEnd(t, admin, templateName(dir, d))
	sc := scope("", dir)

	dsnA := create(t, cfg, envAs(dir, asProcess(t, raw, "proc-a")))
	live := dbName(t, dsnA)
	connA, pidA := liveConn(t, dsnA)

	unheld := testNameSlot(sc, dir, "TestUnheld", 0, 0) // a leftover nobody holds: a run that died before it locked
	if _, err := admin.Exec("CREATE DATABASE " + quote(unheld)); err != nil {
		t.Fatal(err)
	}

	// A killed owner: it claimed a database, created it and died. Its session end releases the lock.
	killedDB, err := sql.Open(testDriver, asProcess(t, raw, "proc-dead"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = killedDB.Close() })
	ctx := context.Background()
	s, err := sessionOf(ctx, killedDB)
	if err != nil {
		t.Fatal(err)
	}
	killed, err := claimDatabase(ctx, s, sc, dir, "TestKilled", 0)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := admin.Exec("CREATE DATABASE " + quote(killed)); err != nil {
		t.Fatal(err)
	}
	dropAtEnd(t, admin, unheld, killed)

	// B sweeps while the killed owner is still alive: nothing of A's or the owner's goes.
	procB := openDB(t, asProcess(t, raw, "proc-b"))
	sweepPrefix(ctx, procB, testPrefix+sc+"_")
	for name, who := range map[string]string{live: "a live owner's", killed: "a not yet dead owner's"} {
		if !exists(t, admin, name) {
			t.Errorf("a sweep dropped %s database %s", who, name)
		}
	}
	if exists(t, admin, unheld) {
		t.Errorf("a sweep left %s, which no process holds", unheld)
	}
	stillServing(t, connA, pidA, "after B's sweep")

	// Kill the owner's session; the lock goes with it, and the next sweep takes its database.
	var pid string
	if err := s.conn.QueryRowContext(ctx, "SELECT pg_backend_pid()").Scan(&pid); err != nil {
		t.Fatal(err)
	}
	if _, err := admin.Exec("SELECT pg_terminate_backend(" + pid + ")"); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(10 * time.Second)
	for exists(t, admin, killed) && time.Now().Before(deadline) {
		sweepPrefix(ctx, procB, testPrefix+sc+"_")
		<-time.After(50 * time.Millisecond)
	}
	if exists(t, admin, killed) {
		t.Errorf("a sweep did not drop %s, whose owner was killed", killed)
	}
	if !exists(t, admin, live) {
		t.Errorf("a sweep dropped the live owner's database %s", live)
	}
	stillServing(t, connA, pidA, "after the killed owner was swept")
}

// A template one process holds is not pruned by another process that builds a newer one.
func TestLiveness_PruneSparesATemplateAnotherProcessUses(t *testing.T) {
	raw := adminURL(t)
	admin := openDB(t, raw)
	dir := checkout(t)
	var built atomic.Int64
	old, newer := seedConfig(nonce(t), &built), seedConfig(nonce(t), &built)
	dOld, _ := digest(old.Migrations)
	dNew, _ := digest(newer.Migrations)
	tmplOld, tmplNew := templateName(dir, dOld), templateName(dir, dNew)
	dropAtEnd(t, admin, tmplOld, tmplNew)

	create(t, old, envAs(dir, asProcess(t, raw, "proc-a")))   // A uses the old template and keeps using it
	create(t, newer, envAs(dir, asProcess(t, raw, "proc-b"))) // B builds a newer one and prunes
	if !exists(t, admin, tmplOld) {
		t.Error("process B pruned the template process A still uses")
	}
	if !exists(t, admin, tmplNew) {
		t.Error("the newer template is missing")
	}
}
