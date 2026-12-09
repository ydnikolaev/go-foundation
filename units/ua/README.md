# ua

Tells what kind of client a User-Agent header names: a search engine's crawler, an AI crawler or agent, any other bot,
or a person. It returns the kind and the name of the list entry that matched, so a caller stores a name and never the
header. Standard library only.

## Install

```sh
go get github.com/ydnikolaev/go-foundation/units/ua@v0.1.0
```

go-foundation is public: no GOPRIVATE, no token, no vendoring.

## Wire

1. Call `ua.Classify(r.UserAgent())` where a request is counted.
2. Switch on the kind: `ua.Search`, `ua.LLM`, `ua.Other` or `ua.Human`.
3. Store the name, not the header: `"GPTBot"`, `"Googlebot"`, `"curl/"`, `"other"` (a bot word no list names), `""` for
   a person.
4. Lists are checked in this order: AI crawlers, search engines, other bots, then the words bot, crawler and spider. An
   AI crawler that contains a search engine's name (`Applebot-Extended` holds `Applebot`) is therefore `llm`.
5. Matching is case-insensitive; an empty header is `human`.

## Configure

Nothing to configure. The lists are fixed in the package.

## API

<!-- api: devkit foundation api; do not edit -->
```go
CONSTANTS
const (
	Search = "search" // a search engine's crawler
	LLM    = "llm"    // an AI crawler or agent
	Other  = "other"  // a link preview, an SEO bot, an HTTP library or any other bot
	Human  = "human"  // none of the above
)
FUNCTIONS
func Classify(ua string) (kind, name string)
```

## Example

Classify headers and print the kind and the matched name (compiled and run as `ExampleClassify`):

```go
func main() {
	for _, header := range []string{
		"Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
		"Mozilla/5.0 (compatible; ClaudeBot/1.0; +https://anthropic.com/claude)",
		"curl/7.85.0",
		"Mozilla/5.0 (compatible; SomeNewBot/1.0)",
		"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
	} {
		kind, name := ua.Classify(header)
		fmt.Printf("%s %q\n", kind, name)
	}
	// search "Googlebot"
	// llm "ClaudeBot"
	// other "curl/"
	// other "other"
	// human ""
}
```

## Extension points

- The kinds are plain strings (`ua.Search`, `ua.LLM`, `ua.Other`, `ua.Human`): compare them, log them or store them as
  they are.
- A bot a list misses is added to the list here, upstream, and released; a header with a bot word is `other` until then.

## Do not

- Do not treat the result as proof: a header is claimed by the client, any script can send `Googlebot`. Verify a crawler
  by reverse DNS or the published IP ranges where it matters.
- Do not use it to block or rate limit on its own; it classifies, it decides nothing.
- Do not store the raw header; store the name.
- Do not copy this package. Extend it here; a copy carries `go-foundation-copy: ua@<sha>` and a removal row.
