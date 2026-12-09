// size: small
package ua

import "testing"

const (
	chrome = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
	iphone = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

func TestClassifyKinds(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct{ ua, kind, name string }{
		{"Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)", Search, "Googlebot"},
		{"Mozilla/5.0 (compatible; YandexBot/3.0; +http://yandex.com/bots)", Search, "YandexBot"},
		{"Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)", Search, "bingbot"},
		{"DuckDuckBot/1.0; (+http://duckduckgo.com/duckduckbot.html)", Search, "DuckDuckBot"},
		{"Applebot/0.1 (+http://www.apple.com/go/applebot)", Search, "Applebot"},
		{"Mozilla/5.0 (compatible; Baiduspider/2.0)", Search, "Baiduspider"},
		{"Mozilla/5.0 (compatible; Yahoo! Slurp; http://help.yahoo.com/help/us/ysearch/slurp)", Search, "Slurp"},
		{"TelegramBot (like TwitterBot)", Other, "TelegramBot"},
		{"facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)", Other, "facebookexternalhit"},
		{"Twitterbot/1.0", Other, "Twitterbot"},
		{"Mozilla/5.0 (compatible; MJ12bot/v1.4.8; http://mj12bot.com/)", Other, "MJ12bot"},
		{"python-requests/2.28.0", Other, "python-requests"},
		{"curl/7.85.0", Other, "curl/"},
		{"Go-http-client/1.1", Other, "Go-http-client"},
		{"Wget/1.21", Other, "wget/"},
		{"Scrapy/2.7.0", Other, "Scrapy"},
		{"Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)", Other, Other},
		{"SomeCrawler/1.0", Other, Other},
		{"Mozilla/5.0 (compatible; SpiderX)", Other, Other},
		{chrome, Human, ""},
		{iphone, Human, ""},
		{"", Human, ""},
	} {
		kind, name := Classify(tc.ua)
		if kind != tc.kind || name != tc.name {
			t.Errorf("Classify(%q) = %q, %q, want %q, %q", tc.ua, kind, name, tc.kind, tc.name)
		}
	}
}

// Every AI crawler and agent a site names is llm and gives its own name, among them the ones that contain a search
// engine's name (Applebot-Extended holds Applebot).
func TestClassifyAIBots(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct{ ua, name string }{
		{"GPTBot/1.0 (+https://openai.com/gptbot)", "GPTBot"},
		{"Mozilla/5.0 (compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot)", "OAI-SearchBot"},
		{"ChatGPT-User/1.0", "ChatGPT-User"},
		{"Mozilla/5.0 (compatible; ClaudeBot/1.0; +https://anthropic.com/claude)", "ClaudeBot"},
		{"Claude-SearchBot/1.0", "Claude-SearchBot"},
		{"Claude-User/1.0", "Claude-User"},
		{"PerplexityBot/1.0", "PerplexityBot"},
		{"Perplexity-User/1.0", "Perplexity-User"},
		{"Google-Extended", "Google-Extended"},
		{"Mozilla/5.0 (Macintosh) AppleWebKit/605.1.15 (Applebot-Extended/0.1)", "Applebot-Extended"},
		{"CCBot/2.0 (https://commoncrawl.org/faq/)", "CCBot"},
		{"meta-externalagent/1.1 (+https://developers.facebook.com/docs/sharing/webmasters/crawler)", "meta-externalagent"},
		{"Mozilla/5.0 (compatible; Amazonbot/0.1; +https://developer.amazon.com/support/amazonbot)", "Amazonbot"},
		{"Anthropic-AI/1.0", "Anthropic-AI"},
	} {
		if kind, name := Classify(tc.ua); kind != LLM || name != tc.name {
			t.Errorf("Classify(%q) = %q, %q, want %q, %q", tc.ua, kind, name, LLM, tc.name)
		}
	}
}

func TestClassifyCaseInsensitive(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct{ ua, kind, name string }{
		{"gptbot/1.0", LLM, "GPTBot"},
		{"CLAUDEBOT/1.0", LLM, "ClaudeBot"},
		{"googlebot/2.1", Search, "Googlebot"},
		{"BINGBOT/2.0", Search, "bingbot"},
		{"CURL/7.85.0", Other, "curl/"},
		{"SOMEBOT", Other, Other},
		{"MOZILLA/5.0 (WINDOWS NT 10.0) CHROME/120", Human, ""},
	} {
		if kind, name := Classify(tc.ua); kind != tc.kind || name != tc.name {
			t.Errorf("Classify(%q) = %q, %q, want %q, %q", tc.ua, kind, name, tc.kind, tc.name)
		}
	}
}
