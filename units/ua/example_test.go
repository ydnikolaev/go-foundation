package ua_test

import (
	"fmt"

	"github.com/ydnikolaev/go-foundation/units/ua"
)

func ExampleClassify() {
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
	// Output:
	// search "Googlebot"
	// llm "ClaudeBot"
	// other "curl/"
	// other "other"
	// human ""
}
