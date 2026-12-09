package jsonld_test

import (
	"fmt"

	"github.com/ydnikolaev/go-foundation/units/jsonld"
)

func ExampleParse() {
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
	// Output:
	// true 1 $
	// $ [Article] Cairo in a day
	// cairo in a day cairo guide
}
