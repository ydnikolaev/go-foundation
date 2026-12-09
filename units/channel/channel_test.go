// size: small
package channel

import "testing"

func TestClassify(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct{ name, host, source, medium, site, want string }{
		{"cpc", "", "", "cpc", "", Paid},
		{"ppc", "", "", "ppc", "", Paid},
		{"email medium", "", "", "email", "", Email},
		{"newsletter source", "", "newsletter", "", "", Email},
		{"partner source", "", "partner_acme", "", "", Partner},
		{"paid wins over search", "google.com", "partner_x", "cpc", "", Paid},
		{"google.com", "google.com", "", "", "", OrganicSearch},
		{"yandex.ru", "yandex.ru", "", "", "", OrganicSearch},
		{"ya.ru", "ya.ru", "", "", "", OrganicSearch},
		{"bing.com", "bing.com", "", "", "", OrganicSearch},
		{"duckduckgo.com", "duckduckgo.com", "", "", "", OrganicSearch},
		{"google.co.uk", "google.co.uk", "", "", "", OrganicSearch},
		{"news.google.com", "news.google.com", "", "", "", OrganicSearch},
		{"www.bing.com", "www.bing.com", "", "", "", OrganicSearch},
		{"telegram", "t.me", "", "", "", Social},
		{"web telegram", "web.telegram.org", "", "", "", Social},
		{"vk", "vk.com", "", "", "", Social},
		{"reddit", "reddit.com", "", "", "", Social},
		{"reddit subdomain", "old.reddit.com", "", "", "", Social},
		{"facebook subdomain", "l.facebook.com", "", "", "", Social},
		{"empty referrer", "", "", "", "", Direct},
		{"direct marker", "direct", "", "", "", Direct},
		{"unknown host", "habr.com", "", "", "", Referral},
		{"not-google.com is no engine", "not-google.com", "", "", "", Referral},
		{"yandexproxy is no engine", "news.yandexproxy.com", "", "", "", Referral},
		{"ya.ruvx.com is no engine", "ya.ruvx.com", "", "", "", Referral},
		{"notbing.com is no engine", "notbing.com", "", "", "", Referral},
		{"the site itself", "example.com", "", "", "example.com", Direct},
		{"another site", "other.com", "", "", "example.com", Referral},
		{"empty site host matches nothing", "example.com", "", "", "", Referral},
	} {
		if got := Classify(tc.host, tc.source, tc.medium, tc.site); got != tc.want {
			t.Errorf("%s: Classify(%q, %q, %q, %q) = %q, want %q", tc.name, tc.host, tc.source, tc.medium, tc.site, got, tc.want)
		}
	}
}

// The assistants' hosts are an answer, and win over the search engine that hosts one of them.
func TestClassifyAnswerEngines(t *testing.T) {
	t.Parallel()
	for _, host := range []string{
		"chatgpt.com", "chat.openai.com", "perplexity.ai", "www.perplexity.ai", "claude.ai", "copilot.microsoft.com",
		"gemini.google.com", "m.gemini.google.com",
	} {
		if got := Classify(host, "", "", ""); got != Answer {
			t.Errorf("Classify(%q) = %q, want %q", host, got, Answer)
		}
	}
	for _, host := range []string{"microsoft.com", "bing.com", "google.com", "openai.com", "notchatgpt.com"} {
		if got := Classify(host, "", "", ""); got == Answer {
			t.Errorf("Classify(%q) = %q, want no answer", host, got)
		}
	}
}

// Name gives the list entry a host matched, and "" for a host no list names.
func TestNameListedOnly(t *testing.T) {
	t.Parallel()
	for host, want := range map[string]string{
		"chatgpt.com":       "chatgpt.com",
		"gemini.google.com": "gemini.google.com",
		"www.google.de":     "google",
		"google.com":        "google",
		"yandex.ru":         "yandex",
		"ya.ru":             "ya.ru",
		"www.bing.com":      "bing.com",
		"t.me":              "t.me",
		"old.reddit.com":    "reddit.com",
		"habr.com":          "",
		"not-google.com":    "",
		"":                  "",
		"direct":            "",
	} {
		if got := Name(host); got != want {
			t.Errorf("Name(%q) = %q, want %q", host, got, want)
		}
	}
}
