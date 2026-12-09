# jsonld

Pulls the JSON-LD blocks and the visible text out of a rendered page's HTML, so a check can compare what the structured
data says with what the page shows. Standard library only.

## Install

```sh
go get github.com/ydnikolaev/go-foundation/units/jsonld@v0.1.0
```

go-foundation is public: no GOPRIVATE, no token, no vendoring.

## Wire

1. `doc := jsonld.Parse(pageHTML)` gives `doc.Blocks` (one per `<script type="application/ld+json">`, with `Path`, `Raw`,
   `Value` and `Err` for invalid JSON), `doc.Objects` (every JSON object, in document order, `@context` not entered) and
   `doc.Visible`.
2. `doc.Nodes()` keeps the objects that carry `@type`; `jsonld.TypeNames(m)` reads the type or types.
3. Read a property whichever way it is spelled: `jsonld.Get(m, "headline")` finds `headline`, `schema:headline` or
   `https://schema.org/headline`; `jsonld.Children(path, name, m)` gives the object-valued elements with their paths;
   `jsonld.Term(s)` reduces a term to its bare name.
4. Compare a value with the page: `jsonld.Normalize(value)` and `doc.Visible` go through the same normalisation, so a
   plain `strings.Contains` is enough.
5. `jsonld.VisibleText(html)` and `jsonld.PlainText(fragment)` work on their own.

## Configure

Nothing to configure.

## API

<!-- api: devkit foundation api; do not edit -->
```go
FUNCTIONS
func Get(m map[string]any, name string) any
func KeyFor(m map[string]any, name string) string
func Normalize(s string) string
func PlainText(fragment string) string
func SortedKeys[V any](m map[string]V) []string
func Term(s string) (name string, ok bool)
func TypeNames(m map[string]any) (names []string, malformed bool)
func VisibleText(pageHTML string) string
TYPES
type Block struct {
	Index int    // 0-based position on the page
	Path  string // "$" for the only block, "ld#N$" (1-based) when the page has several
	Raw   string // body, HTML-unescaped and trimmed
	Value any    // parsed JSON; nil when Err is set
	Err   error  // JSON parse error
}
type Child struct {
	Path string
	M    map[string]any
}
func Children(path, name string, m map[string]any) []Child
type Doc struct {
	Blocks  []Block
	Objects []Object // every JSON object, in document order, keys sorted
	Visible string   // normalised visible text of the page
}
func Parse(pageHTML string) *Doc
func (d *Doc) HasJSONLD() bool
func (d *Doc) Nodes() []Object
type Object struct {
	Path string
	M    map[string]any
}
func (o Object) IsNode() bool
```

## Example

Parse a page and read its nodes and visible text (compiled and run as `ExampleParse`):

```go
func main() {
	page := `<html><head><title>Cairo Guide</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Article","headline":"Cairo in a day"}</script>
</head><body><h1>Cairo in a <b>day</b></h1><script>var hidden = 1</script></body></html>`

	doc := jsonld.Parse(page)
	fmt.Println(doc.HasJSONLD(), len(doc.Blocks), doc.Blocks[0].Path)
	for _, n := range doc.Nodes() {
		names, _ := jsonld.TypeNames(n.M)
		fmt.Println(n.Path, names, jsonld.Get(n.M, "headline"))
	}
	fmt.Println(doc.Visible)
	// true 1 $
	// $ [Article] Cairo in a day
	// cairo in a day cairo guide
}
```

## Extension points

- `Doc`, `Block`, `Object` and `Child` are plain structs: a check of your own walks them, the unit holds no rules.
- `SortedKeys` gives the stable key order the unit itself uses; use it for output that must not change between runs.

## Do not

- Do not treat it as an HTML parser: it reads rendered, well-formed pages with regular expressions. A script that holds
  a closing tag of another hidden element is handled; broken markup is read leniently, its text is kept.
- Do not expect a decomposed accent to match a composed one: `Normalize` folds case and whitespace only. Normalise both
  sides to NFC first if your input mixes them.
- Do not read `doc.Visible` as the meta description: `<head>` is hidden except the `<title>`.
- Do not copy this package. Extend it here; a copy carries `go-foundation-copy: jsonld@<sha>` and a removal row.
