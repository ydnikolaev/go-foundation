package channel_test

import (
	"fmt"

	"github.com/ydnikolaev/go-foundation/units/channel"
)

func ExampleClassify() {
	const site = "example.com"
	fmt.Println(channel.Classify("www.google.de", "", "", site))
	fmt.Println(channel.Classify("chatgpt.com", "", "", site))
	fmt.Println(channel.Classify("l.facebook.com", "", "", site))
	fmt.Println(channel.Classify("example.com", "", "", site))
	fmt.Println(channel.Classify("blog.example.org", "", "", site))
	fmt.Println(channel.Classify("www.google.de", "ads", "cpc", site))
	fmt.Println(channel.Name("old.reddit.com"), channel.Name("www.google.de"), channel.Name("blog.example.org") == "")
	// Output:
	// organic_search
	// answer
	// social
	// direct
	// referral
	// paid
	// reddit.com google true
}
