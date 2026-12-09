// size: small

package jsonld

import (
	"strings"
	"testing"
)

// Tests over literal HTML, plus the one for Normalize (case folded without golang.org/x/text).

func page(ld, body string) string {
	return `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>t</title>` +
		`<script type="application/ld+json">` + ld + `</script></head><body><main>` + body + `</main></body></html>`
}

func TestParseBlocks(t *testing.T) {
	t.Run("no JSON-LD", func(t *testing.T) {
		d := Parse(`<html><body><h1>Hi</h1><script type="application/json">{"a":1}</script></body></html>`)
		if d.HasJSONLD() || len(d.Objects) != 0 {
			t.Errorf("a page with no ld+json block reported %d blocks", len(d.Blocks))
		}
	})

	t.Run("one block gets the bare root path", func(t *testing.T) {
		d := Parse(page(`{"@type":"WebPage","name":"x"}`, "x"))
		if len(d.Blocks) != 1 || d.Blocks[0].Path != "$" || len(d.Objects) != 1 || d.Objects[0].Path != "$" {
			t.Errorf("unexpected parse: %+v", d.Blocks)
		}
	})

	t.Run("several blocks are told apart", func(t *testing.T) {
		html := `<script type="application/ld+json">{"@type":"WebPage"}</script>` +
			`<script type='application/ld+json' data-x="1">[{"@type":"Thing"}]</script>`
		d := Parse(html)
		if len(d.Blocks) != 2 || d.Blocks[0].Path != "ld#1$" || d.Blocks[1].Path != "ld#2$" {
			t.Fatalf("blocks: %+v", d.Blocks)
		}
		if d.Objects[1].Path != "ld#2$[0]" {
			t.Errorf("array root path = %q", d.Objects[1].Path)
		}
	})

	t.Run("body is HTML-unescaped before parsing", func(t *testing.T) {
		d := Parse(`<script type="application/ld+json">{"@type":"WebPage","name":"A &amp; B"}</script>`)
		if d.Blocks[0].Err != nil || d.Objects[0].M["name"] != "A & B" {
			t.Errorf("unescape failed: err=%v obj=%v", d.Blocks[0].Err, d.Objects)
		}
	})

	t.Run("@context subtree is not walked", func(t *testing.T) {
		d := Parse(page(`{"@context":{"name":{"@id":"x","@type":"@id"}},"@type":"WebPage"}`, ""))
		if len(d.Objects) != 1 {
			t.Errorf("walked %d objects, want 1", len(d.Objects))
		}
	})
}

func TestChildren(t *testing.T) {
	m := map[string]any{
		"one":  map[string]any{"a": 1.0},
		"many": []any{map[string]any{"a": 1.0}, "stray"},
	}
	one := Children("$.n", "one", m)
	if len(one) != 1 || one[0].Path != "$.n.one" || one[0].M == nil {
		t.Errorf("single object child: %+v", one)
	}
	many := Children("$.n", "many", m)
	if len(many) != 2 || many[0].Path != "$.n.many[0]" || many[1].M != nil {
		t.Errorf("array children: %+v", many)
	}
	if Children("$", "absent", m) != nil {
		t.Errorf("absent key should have no children")
	}
}

func TestTerm(t *testing.T) {
	cases := []struct {
		in     string
		name   string
		wantOK bool
	}{
		{"Article", "Article", true},
		{"schema:Article", "Article", true},
		{"https://schema.org/Article", "Article", true},
		{"http://schema.org/Article", "Article", true},
		{"ex:Article", "ex:Article", false},
		{"https://example.test/vocab/Article", "https://example.test/vocab/Article", false},
	}
	for _, tc := range cases {
		name, ok := Term(tc.in)
		if name != tc.name || ok != tc.wantOK {
			t.Errorf("Term(%q) = %q, %v; want %q, %v", tc.in, name, ok, tc.name, tc.wantOK)
		}
	}
}

type visibleCase struct {
	name     string
	html     string
	contains []string
	absent   []string
}

// visibleCases are the pages TestVisibleText reads.
var visibleCases = []visibleCase{
	{
		name: "removes script style noscript template head and comments",
		html: `<html><head><title>Tab title</title><meta name="description" content="Meta only text"></head><body><style>.x{}</style>` +
			`<script>var secret="in script"</script><noscript>in noscript</noscript>` +
			`<template><p>in template</p></template><!-- in comment --><p>Shown</p></body></html>`,
		contains: []string{"shown"},
		absent:   []string{"meta only text", "in script", "in noscript", "in template", "in comment", ".x{}"},
	},
	{
		name:     "head closes at its own tag, so a style inside it does not end it early",
		html:     `<html><head><style>x</style>Stray head text</head><body><p>Shown</p></body></html>`,
		contains: []string{"shown"},
		absent:   []string{"stray head text"},
	},
	{
		name:     "the document title is visible, entities unescaped and normalised",
		html:     "<html><head><title>  Visa &amp; Passport\n\t GUIDE </title></head><body><p>Shown</p></body></html>",
		contains: []string{"shown", "visa & passport guide"},
	},
	{
		name:     "a title inside a script string does not count",
		html:     `<html><head><script>var t = "<title>Script title</title>";</script></head><body><p>Shown</p></body></html>`,
		contains: []string{"shown"},
		absent:   []string{"script title"},
	},
	{
		name:     "a script holding </style> does not leak the rest of its text",
		html:     `<body><script>var s = "</style> leaked text";</script><p>Shown</p></body>`,
		contains: []string{"shown"},
		absent:   []string{"leaked text"},
	},
	{
		name:     "inline tags leave no gap and block tags separate words",
		html:     `<p><span>Cairo</span>, <span>Egypt</span> and <b>Ca</b>iro</p><ul><li>Nile</li><li>Giza</li></ul>`,
		contains: []string{"cairo, egypt and cairo", "nile giza"},
	},
	{
		name:     "a bare < in prose is not a tag, header is not head",
		html:     `<body><header>Site header</header><p>1 < 2 and 3 > 2</p></body>`,
		contains: []string{"site header", "1 < 2 and 3 > 2"},
	},
	{
		name:     "entities are unescaped and whitespace, the no-break space too, collapsed",
		html:     "<p>Visa&nbsp;for\n\n   <b>Egypt</b> &amp; Jordan</p>",
		contains: []string{"visa for egypt & jordan"},
	},
	{
		name:     "img alt and aria-label are appended",
		html:     `<img src="a.jpg" alt="Stamp photo"><button aria-label='Open menu'>x</button><span alt="not an img">y</span>`,
		contains: []string{"stamp photo", "open menu"},
		absent:   []string{"not an img"},
	},
}

func TestVisibleText(t *testing.T) {
	for _, tc := range visibleCases {
		t.Run(tc.name, func(t *testing.T) {
			got := VisibleText(tc.html)
			for _, want := range tc.contains {
				if !strings.Contains(got, want) {
					t.Errorf("visible text %q lacks %q", got, want)
				}
			}
			for _, bad := range tc.absent {
				if strings.Contains(got, bad) {
					t.Errorf("visible text %q should not contain %q", got, bad)
				}
			}
		})
	}
}

func TestNormalizeFoldsWithoutX(t *testing.T) {
	// the delta: case folds rune by rune, Latin and Cyrillic alike; no module outside the standard library does it
	if got, want := Normalize("  CAFÉ\tЗюрих  "), "café зюрих"; got != want {
		t.Errorf("Normalize = %q, want %q", got, want)
	}
	if Normalize("Играет В ЧАТЕ") != Normalize("играет в чате") {
		t.Errorf("Cyrillic case does not fold")
	}
	for _, s := range []string{"  A\tB  ", "STRASSE Straße", "é", "İstanbul", "ΟΔΟΣ"} {
		once := Normalize(s)
		if twice := Normalize(once); twice != once {
			t.Errorf("Normalize(%q) is not idempotent: %q -> %q", s, once, twice)
		}
	}
}
