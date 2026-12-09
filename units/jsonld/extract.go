// Package jsonld pulls the JSON-LD blocks and the visible text out of a rendered page's HTML. It imports the standard
// library only.
//
// Normalize folds case rune by rune with unicode.ToLower(ToUpper) and leaves the composition alone, so no
// golang.org/x/text is needed. Both sides of a visibility match go through the same Normalize; a string whose only
// difference is a decomposed accent (NFD against NFC) is not matched.
package jsonld

import (
	"encoding/json"
	"fmt"
	"html"
	"regexp"
	"sort"
	"strings"
	"unicode"
)

// jsonLDBlockRe matches every <script type="application/ld+json"> block.
var jsonLDBlockRe = regexp.MustCompile(`(?is)<script[^>]+type\s*=\s*["']application/ld\+json["'][^>]*>(.*?)</script>`)

// Block is one JSON-LD script block of a page.
type Block struct {
	Index int    // 0-based position on the page
	Path  string // "$" for the only block, "ld#N$" (1-based) when the page has several
	Raw   string // body, HTML-unescaped and trimmed
	Value any    // parsed JSON; nil when Err is set
	Err   error  // JSON parse error
}

// Object is one JSON object found anywhere in a block (the @context subtree excluded). A node is an Object whose M carries
// "@type".
type Object struct {
	Path string
	M    map[string]any
}

// IsNode reports whether the object carries @type.
func (o Object) IsNode() bool {
	_, ok := o.M["@type"]
	return ok
}

// Doc is everything the checks need from one page.
type Doc struct {
	Blocks  []Block
	Objects []Object // every JSON object, in document order, keys sorted
	Visible string   // normalised visible text of the page
}

// Parse extracts the JSON-LD blocks and the visible text of a page's HTML.
func Parse(pageHTML string) *Doc {
	d := &Doc{Visible: VisibleText(pageHTML)}
	matches := jsonLDBlockRe.FindAllStringSubmatch(pageHTML, -1)
	for i, m := range matches {
		b := Block{Index: i, Path: "$", Raw: strings.TrimSpace(html.UnescapeString(m[1]))}
		if len(matches) > 1 {
			b.Path = fmt.Sprintf("ld#%d$", i+1)
		}
		var v any
		if err := json.Unmarshal([]byte(b.Raw), &v); err != nil {
			b.Err = err
		} else {
			b.Value = v
			walkObjects(b.Path, v, func(path string, m map[string]any) {
				d.Objects = append(d.Objects, Object{Path: path, M: m})
			})
		}
		d.Blocks = append(d.Blocks, b)
	}
	return d
}

// HasJSONLD reports whether the page carried at least one JSON-LD block.
func (d *Doc) HasJSONLD() bool { return len(d.Blocks) > 0 }

// Nodes returns the objects that carry @type.
func (d *Doc) Nodes() []Object {
	var out []Object
	for _, o := range d.Objects {
		if o.IsNode() {
			out = append(out, o)
		}
	}
	return out
}

// SortedKeys is the keys of m in order.
func SortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

// walkObjects calls fn for every JSON object under val, parents before children. The value of "@context" is a term dictionary,
// not page content, and is not entered.
func walkObjects(path string, val any, fn func(path string, m map[string]any)) {
	switch t := val.(type) {
	case map[string]any:
		fn(path, t)
		for _, k := range SortedKeys(t) {
			if k == "@context" {
				continue
			}
			walkObjects(path+"."+k, t[k], fn)
		}
	case []any:
		for i, e := range t {
			walkObjects(fmt.Sprintf("%s[%d]", path, i), e, fn)
		}
	}
}

// Term reduces a term spelled bare (`Article`), `schema:Article`, `https://schema.org/Article` or `http://schema.org/Article` to
// its bare name. ok is false for a term in another namespace.
func Term(s string) (name string, ok bool) {
	for _, p := range []string{"https://schema.org/", "http://schema.org/", "schema:"} {
		if rest, found := strings.CutPrefix(s, p); found {
			return rest, true
		}
	}
	if strings.Contains(s, ":") {
		return s, false
	}
	return s, true
}

// KeyFor returns the key under which m carries the schema.org property name: the bare spelling when present, else the first key
// (in sorted order) that Term reduces to name. It returns name itself when the property is absent.
func KeyFor(m map[string]any, name string) string {
	if _, ok := m[name]; ok {
		return name
	}
	for _, k := range SortedKeys(m) {
		if bare, ok := Term(k); ok && bare == name {
			return k
		}
	}
	return name
}

// Get reads the schema.org property name from m whichever way it is spelled.
func Get(m map[string]any, name string) any {
	return m[KeyFor(m, name)]
}

// Child is one object-valued element of a property.
type Child struct {
	Path string
	M    map[string]any
}

// Children returns the elements of m[key], whether the value is one object or an array of them, with the JSON path each one
// lives at. Non-object elements are returned with a nil M so a caller can report them.
func Children(path, name string, m map[string]any) []Child {
	key := KeyFor(m, name)
	val, ok := m[key]
	if !ok || val == nil {
		return nil
	}
	base := path + "." + key
	if arr, isArr := val.([]any); isArr {
		out := make([]Child, 0, len(arr))
		for i, e := range arr {
			obj, _ := e.(map[string]any)
			out = append(out, Child{Path: fmt.Sprintf("%s[%d]", base, i), M: obj})
		}
		return out
	}
	obj, _ := val.(map[string]any)
	return []Child{{Path: base, M: obj}}
}

// TypeNames returns the string members of a node's @type, plus whether any member was not a string.
func TypeNames(m map[string]any) (names []string, malformed bool) {
	switch t := m["@type"].(type) {
	case string:
		return []string{t}, false
	case []any:
		for _, e := range t {
			if s, ok := e.(string); ok {
				names = append(names, s)
			} else {
				malformed = true
			}
		}
		return names, malformed
	case nil:
		return nil, false
	default:
		return nil, true
	}
}

// --- visible text ------------------------------------------------------------

var (
	commentRe = regexp.MustCompile(`(?s)<!--.*?-->`)
	// hiddenOpenRe finds the opening tag of an element whose text is never on screen. \b keeps <head> from matching <header>.
	hiddenOpenRe = regexp.MustCompile(`(?is)<(script|style|noscript|template|head)\b[^>]*>`)
	// headlessOpenRe is hiddenOpenRe without <head>: the pass that leaves the head in place so its <title> can be read.
	headlessOpenRe = regexp.MustCompile(`(?is)<(script|style|noscript|template)\b[^>]*>`)
	titleRe        = regexp.MustCompile(`(?is)<title\b[^>]*>(.*?)</title\s*>`)
	openTagRe      = regexp.MustCompile(`(?is)<([a-z][a-z0-9-]*)\b[^>]*>`)
	ariaLabelRe    = regexp.MustCompile(`(?is)\baria-label\s*=\s*(?:"([^"]*)"|'([^']*)')`)
	altRe          = regexp.MustCompile(`(?is)\balt\s*=\s*(?:"([^"]*)"|'([^']*)')`)
	// anyTagRe matches a tag, closing tag, doctype or processing instruction; group 1 is the tag name when there is one. A bare
	// "<" in prose ("a < b") is not a tag.
	anyTagRe = regexp.MustCompile(`(?s)<(?:/?([a-zA-Z][a-zA-Z0-9-]*)|[!?])[^>]*>`)
)

// hiddenCloseRe closes each hidden element at ITS OWN closing tag, so a <script> holding the text "</style>" does not end early.
var hiddenCloseRe = map[string]*regexp.Regexp{
	"script":   regexp.MustCompile(`(?i)</script\s*>`),
	"style":    regexp.MustCompile(`(?i)</style\s*>`),
	"noscript": regexp.MustCompile(`(?i)</noscript\s*>`),
	"template": regexp.MustCompile(`(?i)</template\s*>`),
	"head":     regexp.MustCompile(`(?i)</head\s*>`),
}

// inlineTags are the elements that sit inside a word or a line of text: removing one leaves no gap (`<b>Ca</b>iro` reads
// "Cairo"). Every other tag separates text and becomes a space.
var inlineTags = map[string]bool{
	"span": true, "a": true, "b": true, "i": true, "em": true, "strong": true,
	"small": true, "sup": true, "sub": true, "mark": true, "abbr": true,
	"code": true, "bdi": true, "bdo": true, "u": true, "s": true, "time": true,
	"cite": true, "q": true, "wbr": true,
}

// stripElements removes every element openRe names (group 1 is the element name) in one left-to-right pass. An opening tag
// with no closing tag is dropped alone and its text is kept (the lenient side).
func stripElements(s string, openRe *regexp.Regexp) string {
	var sb strings.Builder
	for {
		loc := openRe.FindStringSubmatchIndex(s)
		if loc == nil {
			sb.WriteString(s)
			return sb.String()
		}
		name := strings.ToLower(s[loc[2]:loc[3]])
		sb.WriteString(s[:loc[0]])
		sb.WriteByte(' ')
		rest := s[loc[1]:]
		if end := hiddenCloseRe[name].FindStringIndex(rest); end != nil {
			s = rest[end[1]:]
		} else {
			s = rest
		}
	}
}

// PlainText turns an HTML fragment into text: tags removed (an inline tag leaves no gap, any other becomes a space) and
// entities unescaped. It is not normalised; pass the result to Normalize.
func PlainText(fragment string) string {
	stripped := anyTagRe.ReplaceAllStringFunc(fragment, func(tag string) string {
		if m := anyTagRe.FindStringSubmatch(tag); m != nil && inlineTags[strings.ToLower(m[1])] {
			return ""
		}
		return " "
	})
	return html.UnescapeString(stripped)
}

// documentTitle returns the text of the page's first <title> that is not inside a script, style, noscript or template. A
// browser tab and a search snippet show it, so it counts as visible; the rest of <head> (the meta description included) does
// not.
func documentTitle(s string) string {
	if m := titleRe.FindStringSubmatch(stripElements(s, headlessOpenRe)); m != nil {
		return PlainText(m[1])
	}
	return ""
}

// VisibleText is the page's rendered text: comments and <script>, <style>, <noscript>, <template>, <head> removed, tags
// stripped, entities unescaped, plus the document <title>, every <img alt> and every aria-label value, then normalised with
// Normalize.
func VisibleText(pageHTML string) string {
	s := commentRe.ReplaceAllString(pageHTML, " ")
	title := documentTitle(s)
	s = stripElements(s, hiddenOpenRe)

	var attrs []string
	for _, tag := range openTagRe.FindAllStringSubmatch(s, -1) {
		if m := ariaLabelRe.FindStringSubmatch(tag[0]); m != nil {
			attrs = append(attrs, m[1]+m[2])
		}
		if strings.EqualFold(tag[1], "img") {
			if m := altRe.FindStringSubmatch(tag[0]); m != nil {
				attrs = append(attrs, m[1]+m[2])
			}
		}
	}

	s = PlainText(s) + " " + title
	for _, a := range attrs {
		s += " " + html.UnescapeString(a)
	}
	return Normalize(s)
}

// fold reads every case of a letter as one lower-case rune: the upper case first, so a final sigma and the Kelvin sign meet
// their plain letters.
func fold(r rune) rune { return unicode.ToLower(unicode.ToUpper(r)) }

// Normalize is the one normalisation both sides of the visibility match go through: simple case folding and whitespace
// collapsed to single spaces.
func Normalize(s string) string {
	return strings.Join(strings.Fields(strings.Map(fold, s)), " ")
}
