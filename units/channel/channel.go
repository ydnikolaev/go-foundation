// Package channel classifies the traffic channel of a visit from its referrer host and UTM parameters, and names the
// listed host a referrer matched. A unit: it imports nothing of this project, only the standard library.
//
// Behaviour worth knowing:
//   - Answer is a channel of its own: the AI assistants' hosts are checked before search (gemini.google.com is an answer
//     engine, not google.*);
//   - ya.ru joins the search engines; web.telegram.org and reddit.com join the social hosts;
//   - a listed domain matches its subdomains too (l.facebook.com, old.reddit.com);
//   - Name gives the list entry a host matched.
package channel

import "strings"

// The channels Classify returns.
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

// answerHosts are the AI assistants' hosts. A subdomain of an entry matches it.
var answerHosts = []string{
	"chatgpt.com", "chat.openai.com", "perplexity.ai", "claude.ai", "copilot.microsoft.com", "gemini.google.com",
}

// searchEngines are the engines' hosts. An entry ending in a dot is a stem (google. is google.com, google.co.uk and
// www.google.de); any other entry is a domain and matches its subdomains.
var searchEngines = []string{"google.", "yandex.", "ya.ru", "bing.com", "duckduckgo.com"}

// socialHosts are the social networks' and messengers' hosts. A subdomain of an entry matches it.
var socialHosts = []string{
	"t.me", "web.telegram.org", "vk.com", "facebook.com", "twitter.com", "x.com", "linkedin.com", "instagram.com",
	"ok.ru", "tiktok.com", "reddit.com",
}

// Classify maps a referrer host and the UTM parameters to a traffic channel. Priority: paid, email, partner, answer,
// organic_search, social, direct, referral.
//
// siteHost is the current site's host: a referrer of the site itself is direct, so a move between its pages is not
// third-party traffic. An empty siteHost never matches.
func Classify(referrerHost, utmSource, utmMedium, siteHost string) string {
	switch {
	case utmMedium == "cpc" || utmMedium == "ppc":
		return Paid
	case utmMedium == "email" || utmSource == "newsletter":
		return Email
	case strings.HasPrefix(utmSource, "partner_"):
		return Partner
	case matches(referrerHost, answerHosts) != "":
		return Answer
	case matches(referrerHost, searchEngines) != "":
		return OrganicSearch
	case matches(referrerHost, socialHosts) != "":
		return Social
	case referrerHost == "" || referrerHost == "direct" || (siteHost != "" && referrerHost == siteHost):
		return Direct
	}
	return Referral
}

// Name returns the list entry host matched: the engine's stem for a stem entry ("google" for www.google.de), the
// listed domain otherwise ("chatgpt.com" for chatgpt.com, "reddit.com" for old.reddit.com). An unlisted host gives "".
func Name(host string) string {
	for _, list := range [][]string{answerHosts, searchEngines, socialHosts} {
		if n := matches(host, list); n != "" {
			return strings.TrimSuffix(n, ".")
		}
	}
	return ""
}

// matches returns the entry of list that host matches, or "". The most specific list wins by order: a host matches the
// first entry it fits.
func matches(host string, list []string) string {
	for _, e := range list {
		if fits(host, e) {
			return e
		}
	}
	return ""
}

// fits reports whether host is entry, or a subdomain of it; a stem (a trailing dot) fits as the host's first label
// (google.com) or after any (www.google.de).
func fits(host, entry string) bool {
	if host == "" {
		return false
	}
	if strings.HasSuffix(entry, ".") {
		return strings.HasPrefix(host, entry) || strings.Contains(host, "."+entry)
	}
	return host == entry || strings.HasSuffix(host, "."+entry)
}
