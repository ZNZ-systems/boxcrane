// Command site turns the guides in docs/ into pages of the website, so that
// people, search engines and AI assistants can read them there. It writes one
// folder per guide and a sitemap, and fails if a page links to something missing.
//
// Run it from anywhere in the repository: go run -C tools/site .
//
// It is a module of its own to keep the Markdown library out of boxcrane's go.mod.
package main

import (
	"bytes"
	"encoding/xml"
	"fmt"
	"html"
	"log"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/yuin/goldmark"
	"github.com/yuin/goldmark/extension"
	"github.com/yuin/goldmark/parser"
)

const (
	docs = "../../docs"
	site = "https://pzep1.github.io/boxcrane/"
)

type page struct {
	source, path, title, description string
}

var pages = []page{
	{"agent-guide.md", "agents", "Throwaway Linux VMs for coding agents on a Mac",
		"Let Claude Code or any MCP agent run code in its own Linux VM on your Mac, using Apple's container. Every command, exit code and MCP option of boxcrane."},
	{"compose.md", "compose", "Run Docker Compose files with Apple container",
		"Start a Compose file on Apple's container with boxcrane up: service names, health checks, volumes and networks. What works, and what does not yet."},
	{"configuration.md", "configuration", "Themes, settings and custom commands",
		"Themes, layout, logs, refresh rate and your own commands for boxcrane, the terminal app for Apple's container."},
}

var (
	style = regexp.MustCompile(`(?s)<style>(.*?)</style>`)
	icon  = regexp.MustCompile(`<link rel="icon"[^>]*>`)
	link  = regexp.MustCompile(`(?:href|src|poster)="([^"]*)"`)
	guide = regexp.MustCompile(`href="([a-z-]+\.md)(#[^"]*)?"`)
)

func main() {
	log.SetFlags(0)
	home := string(read("index.html"))
	look, mark := style.FindStringSubmatch(home), icon.FindString(home)
	if look == nil || mark == "" {
		log.Fatal("site: docs/index.html has no <style> or icon to share")
	}
	markdown := goldmark.New(goldmark.WithExtensions(extension.GFM), goldmark.WithParserOptions(parser.WithAutoHeadingID()))

	addresses := []string{site}
	for _, p := range pages {
		var body bytes.Buffer
		if err := markdown.Convert(read(p.source), &body); err != nil {
			log.Fatal(err)
		}
		write(filepath.Join(p.path, "index.html"), render(p, look[1], mark, inSite(body.String())))
		addresses = append(addresses, site+p.path+"/")
	}

	write("sitemap.xml", sitemap(addresses))
	check("index.html", home)
	for _, p := range pages {
		file := filepath.Join(p.path, "index.html")
		check(file, string(read(file)))
	}
	fmt.Printf("%d pages and a sitemap\n", len(pages))
}

// inSite points links between guides at their pages. Links to guides that are
// not on the website go to GitHub.
func inSite(body string) string {
	return guide.ReplaceAllStringFunc(body, func(match string) string {
		part := guide.FindStringSubmatch(match)
		for _, p := range pages {
			if p.source == part[1] {
				return fmt.Sprintf(`href="../%s/%s"`, p.path, part[2])
			}
		}
		return fmt.Sprintf(`href="https://github.com/pzep1/boxcrane/blob/main/docs/%s%s"`, part[1], part[2])
	})
}

func render(p page, look, mark, body string) string {
	var nav strings.Builder
	for _, other := range pages {
		current := ""
		if other.path == p.path {
			current = ` aria-current="page"`
		}
		fmt.Fprintf(&nav, "\n    <a href=\"../%s/\"%s>%s</a>", other.path, current, strings.ToUpper(other.path[:1])+other.path[1:])
	}
	return fmt.Sprintf(`<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%[1]s | boxcrane</title>
<meta name="description" content="%[2]s">
<link rel="canonical" href="%[3]s">
<link rel="alternate" type="text/markdown" href="../%[4]s">
<meta property="og:type" content="article">
<meta property="og:title" content="%[1]s">
<meta property="og:description" content="%[2]s">
<meta property="og:url" content="%[3]s">
<meta property="og:image" content="%[5]smedia/card.png">
<meta name="twitter:card" content="summary_large_image">
<meta name="color-scheme" content="dark">
<meta name="theme-color" content="#000000">
%[6]s
<style>%[7]s
  header b a { text-decoration: none; }
  header { flex-wrap: wrap; gap: .75rem 1.5rem; }
  [aria-current] { color: var(--text); }
  article { max-width: 54rem; padding-top: clamp(1.5rem, 5vw, 4rem); display: grid; gap: 1.1rem; }
  article > * { min-width: 0; }
  article > p, article > ul { max-width: 46rem; }
  article h1 { font-size: clamp(2rem, 5vw, 3.25rem); line-height: 1.05; max-width: none; margin-bottom: .5rem; }
  article h2 { font-size: 1.5rem; margin-top: 2rem; }
  article ul, article ol { padding-left: 1.2rem; display: grid; gap: .5rem; }
  article code { font: .9em var(--mono); white-space: normal; overflow-wrap: anywhere; }
  article pre code { font: inherit; white-space: pre; }
  article table { display: block; overflow-x: auto; border-spacing: 0; }
  article th, article td { text-align: left; vertical-align: top; padding: .6rem 1.25rem .6rem 0; border-bottom: 1px solid var(--slot); min-width: 11rem; }
</style>
</head>
<body>
<header>
  <b><a href="../">boxcrane</a></b>
  <nav aria-label="Main">%[8]s
    <a href="https://github.com/pzep1/boxcrane">GitHub</a>
  </nav>
</header>
<main>
<article>
%[9]s</article>
</main>
<footer>
  <a href="../#dashboard">Try the dashboard in your browser</a>
  <a href="../%[4]s">This page as Markdown</a>
</footer>
</body>
</html>
`, html.EscapeString(p.title), html.EscapeString(p.description), site+p.path+"/", p.source, site, mark, strings.TrimRight(look, "\n "), nav.String(), body)
}

func sitemap(addresses []string) string {
	type address struct {
		Loc string `xml:"loc"`
	}
	set := struct {
		XMLName xml.Name  `xml:"urlset"`
		Space   string    `xml:"xmlns,attr"`
		URLs    []address `xml:"url"`
	}{Space: "http://www.sitemaps.org/schemas/sitemap/0.9"}
	for _, a := range addresses {
		set.URLs = append(set.URLs, address{a})
	}
	out, err := xml.MarshalIndent(set, "", "  ")
	if err != nil {
		log.Fatal(err)
	}
	return xml.Header + string(out) + "\n"
}

// check follows the links of a page to other files of the website.
func check(file, body string) {
	for _, match := range link.FindAllStringSubmatch(body, -1) {
		target, _, _ := strings.Cut(html.UnescapeString(match[1]), "#")
		if target == "" || strings.Contains(target, ":") {
			continue
		}
		if _, err := os.Stat(filepath.Join(docs, filepath.Dir(file), target)); err != nil {
			log.Fatalf("site: docs/%s links to %q, which does not exist", file, match[1])
		}
	}
}

func read(name string) []byte {
	data, err := os.ReadFile(filepath.Join(docs, name))
	if err != nil {
		log.Fatal(err)
	}
	return data
}

func write(name, body string) {
	path := filepath.Join(docs, name)
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		log.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), 0o644); err != nil {
		log.Fatal(err)
	}
}
