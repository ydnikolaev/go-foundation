# channel

Names the traffic channel of a visit from its referrer host and UTM parameters: paid, email, partner, answer (an AI
assistant), organic search, social, direct or referral. `Name` gives the list entry a host matched. Standard library
only.

## Install

```sh
go get github.com/ydnikolaev/go-foundation/units/channel@v0.1.0
```

go-foundation is public: no GOPRIVATE, no token, no vendoring.

## Wire

1. Take the referrer's host (not the whole URL), `utm_source`, `utm_medium` and your own site's host.
2. Call `channel.Classify(referrerHost, utmSource, utmMedium, siteHost)`; store the returned constant.
3. Priority, first match wins: `Paid` (medium `cpc` or `ppc`), `Email` (medium `email` or source `newsletter`),
   `Partner` (source starts with `partner_`), `Answer`, `OrganicSearch`, `Social`, `Direct`, `Referral`.
4. A referrer of the site itself is `Direct`, so a move between your pages is not third-party traffic.
5. `channel.Name(host)` gives the matched list entry (`reddit.com` for `old.reddit.com`, `google` for `www.google.de`)
   or `""` for an unlisted host.

## Configure

Nothing to configure. The host lists are fixed in the package: a listed domain matches its subdomains, and an entry
ending in a dot (`google.`) is a stem that matches `google.com`, `google.co.uk` and `www.google.de`.

## API

<!-- api: devkit foundation api; do not edit -->
```go
CONSTANTS
const (
	Paid          = "paid"
	Email         = "email"
	Partner       = "partner"
	Answer        = "answer"
	OrganicSearch = "organic_search"
	Social        = "social"
	Direct        = "direct"
	Referral      = "referral"
)
FUNCTIONS
func Classify(referrerHost, utmSource, utmMedium, siteHost string) string
func Name(host string) string
```

## Example

Classify a few visits (compiled and run as `ExampleClassify`):

```go
func main() {
	const site = "example.com"
	fmt.Println(channel.Classify("www.google.de", "", "", site))
	fmt.Println(channel.Classify("chatgpt.com", "", "", site))
	fmt.Println(channel.Classify("l.facebook.com", "", "", site))
	fmt.Println(channel.Classify("example.com", "", "", site))
	fmt.Println(channel.Classify("blog.example.org", "", "", site))
	fmt.Println(channel.Classify("www.google.de", "ads", "cpc", site))
	fmt.Println(channel.Name("old.reddit.com"), channel.Name("www.google.de"), channel.Name("blog.example.org") == "")
	// organic_search
	// answer
	// social
	// direct
	// referral
	// paid
	// reddit.com google true
}
```

## Extension points

- The channels are plain strings (`channel.Paid`, `channel.Answer`, ...): compare, log or store them as they are.
- A host a list misses is added to the list here, upstream, and released; until then it is `referral`.

## Do not

- Do not pass a URL or a `Referer` header: pass the host only.
- Do not rely on the UTM checks being case-insensitive: `cpc` and `email` match as written, so lower-case them first.
- Do not copy this package. Extend it here; a copy carries `go-foundation-copy: channel@<sha>` and a removal row.
