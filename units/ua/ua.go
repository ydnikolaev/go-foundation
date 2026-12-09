// Package ua tells what kind of client a User-Agent header names: a search engine's crawler, an AI crawler or agent, any
// other bot, or a person. A unit: it imports nothing of this project, only the standard library.
//
// Behaviour worth knowing:
//   - Classify also returns the list entry that matched, so a caller stores a name, never the header;
//   - matching is case-insensitive;
//   - the llm list holds the AI crawlers and agents a site names in its robots.txt (OAI-SearchBot, Claude-SearchBot,
//     Claude-User, Perplexity-User, Google-Extended, Applebot-Extended, CCBot, meta-externalagent, Amazonbot, ...);
//   - the search list keeps the engines only; link previews, SEO bots and HTTP libraries are other;
//   - a header with the word bot, crawler or spider that no list names is other, named "other".
package ua

import "strings"

// The kinds Classify returns.
const (
	Search = "search" // a search engine's crawler
	LLM    = "llm"    // an AI crawler or agent
	Other  = "other"  // a link preview, an SEO bot, an HTTP library or any other bot
	Human  = "human"  // none of the above
)

// llmBots are the AI crawlers and agents. Listed before the search engines: Applebot-Extended contains Applebot.
var llmBots = []string{
	"GPTBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "Claude-SearchBot", "Claude-User", "Claude-Web",
	"Anthropic-AI", "PerplexityBot", "Perplexity-User", "Google-Extended", "Applebot-Extended", "CCBot",
	"meta-externalagent", "Amazonbot", "YouBot", "cohere-ai", "CohereBot", "Amazon-Kendra", "Diffbot",
}

// searchBots are the search engines' crawlers.
var searchBots = []string{
	"Googlebot", "bingbot", "YandexBot", "DuckDuckBot", "Applebot", "Baiduspider", "Slurp",
}

// otherBots are the link previews, the SEO bots, the HTTP libraries and the headless browsers.
var otherBots = []string{
	"TelegramBot", "facebookexternalhit", "Twitterbot", "LinkedInBot", "WhatsApp",
	"MJ12bot", "AhrefsBot", "SemrushBot",
	"python-requests", "curl/", "wget/", "Go-http-client", "Java/", "Scrapy", "libwww-perl",
	"axios/", "node-fetch", "okhttp/", "Dalvik/", "HeadlessChrome", "PhantomJS",
}

// botWords mark a header that no list names as a bot all the same.
var botWords = []string{"bot", "crawler", "spider"}

// Classify returns the kind of the client behind header ua (Search, LLM, Other or Human) and name, the list entry that
// matched ("other" for a bot word no list names, "" for a person). The match is case-insensitive.
func Classify(ua string) (kind, name string) {
	if ua == "" {
		return Human, ""
	}
	low := strings.ToLower(ua)
	for _, l := range []struct {
		kind  string
		names []string
	}{{LLM, llmBots}, {Search, searchBots}, {Other, otherBots}} {
		if n := firstIn(low, l.names); n != "" {
			return l.kind, n
		}
	}
	for _, w := range botWords {
		if strings.Contains(low, w) {
			return Other, Other
		}
	}
	return Human, ""
}

// firstIn returns the first entry of names that the lower-cased header contains, as written in names, or "".
func firstIn(low string, names []string) string {
	for _, n := range names {
		if strings.Contains(low, strings.ToLower(n)) {
			return n
		}
	}
	return ""
}
