package compose

import (
	"slices"
	"strings"

	"gopkg.in/yaml.v3"
)

// Compose allows several spellings for most things: a string or a list, a list
// or a mapping. These helpers read a node whichever way it was written, follow
// aliases, and apply "<<" merges.

func resolve(node *yaml.Node) *yaml.Node {
	for node != nil && node.Kind == yaml.AliasNode {
		node = node.Alias
	}
	return node
}

type pair struct {
	key   string
	value *yaml.Node
}

// pairs lists a mapping in order. Keys written out win over merged ones.
func pairs(node *yaml.Node) []pair {
	return mergedPairs(node, nil)
}

// mergedPairs keeps track of the mappings it is inside of, because a file can
// merge a mapping into itself.
func mergedPairs(node *yaml.Node, inside []*yaml.Node) []pair {
	node = resolve(node)
	if node == nil || node.Kind != yaml.MappingNode || slices.Contains(inside, node) {
		return nil
	}
	inside = append(inside[:len(inside):len(inside)], node)
	var out, merged []pair
	seen := map[string]bool{}
	for i := 0; i+1 < len(node.Content); i += 2 {
		key, value := node.Content[i], node.Content[i+1]
		if key.Value == "<<" {
			sources := []*yaml.Node{value}
			if list := resolve(value); list != nil && list.Kind == yaml.SequenceNode {
				sources = list.Content
			}
			for _, source := range sources {
				merged = append(merged, mergedPairs(source, inside)...)
			}
			continue
		}
		seen[key.Value] = true
		out = append(out, pair{key.Value, value})
	}
	for _, entry := range merged {
		if !seen[entry.key] {
			seen[entry.key] = true
			out = append(out, entry)
		}
	}
	return out
}

// fields is a mapping by key, or nil when the node is not a mapping.
func fields(node *yaml.Node) map[string]*yaml.Node {
	node = resolve(node)
	if node == nil || node.Kind != yaml.MappingNode {
		return nil
	}
	out := map[string]*yaml.Node{}
	for _, entry := range pairs(node) {
		out[entry.key] = entry.value
	}
	return out
}

func items(node *yaml.Node) []*yaml.Node {
	node = resolve(node)
	if node == nil || node.Kind != yaml.SequenceNode {
		return nil
	}
	return node.Content
}

func oneOrMany(node *yaml.Node) []*yaml.Node {
	if list := items(node); list != nil {
		return list
	}
	if node = resolve(node); node == nil || node.Kind == 0 {
		return nil
	}
	return []*yaml.Node{node}
}

// text is a scalar's value, or "" for null and everything else.
func text(node *yaml.Node) string {
	node = resolve(node)
	if node == nil || node.Kind != yaml.ScalarNode || node.Tag == "!!null" {
		return ""
	}
	return strings.TrimSpace(node.Value)
}

func texts(node *yaml.Node) []string {
	var out []string
	for _, item := range oneOrMany(node) {
		if value := text(item); value != "" {
			out = append(out, value)
		}
	}
	return out
}

// names reads a list of names or the keys of a mapping.
func names(node *yaml.Node) []string {
	if entries := pairs(node); entries != nil {
		out := make([]string, 0, len(entries))
		for _, entry := range entries {
			out = append(out, entry.key)
		}
		return out
	}
	return texts(node)
}

// assignments reads "KEY=VALUE" items or a mapping. A key without a value stays
// bare, which means "take it from the environment".
func assignments(node *yaml.Node) []string {
	entries := pairs(node)
	if entries == nil {
		return texts(node)
	}
	out := make([]string, 0, len(entries))
	for _, entry := range entries {
		value := resolve(entry.value)
		if value == nil || value.Tag == "!!null" {
			out = append(out, entry.key)
			continue
		}
		out = append(out, entry.key+"="+value.Value)
	}
	return out
}

// command reads a list of words or a shell-like string.
func command(node *yaml.Node) []string {
	if list := items(node); list != nil {
		out := make([]string, 0, len(list))
		for _, item := range list {
			if item = resolve(item); item != nil {
				out = append(out, item.Value)
			}
		}
		return out
	}
	return splitWords(text(node))
}

// interpolateNode replaces variables in every value. Keys are left alone.
func interpolateNode(node *yaml.Node, lookup Variables, missing func(string)) error {
	switch node.Kind {
	case yaml.ScalarNode:
		value, err := interpolate(node.Value, lookup, missing)
		if err != nil {
			return err
		}
		node.Value = value
	case yaml.MappingNode:
		for i := 1; i < len(node.Content); i += 2 {
			if err := interpolateNode(node.Content[i], lookup, missing); err != nil {
				return err
			}
		}
	default:
		for _, child := range node.Content {
			if err := interpolateNode(child, lookup, missing); err != nil {
				return err
			}
		}
	}
	return nil
}
