package compose

import (
	"bufio"
	"fmt"
	"os"
	"strings"
)

// Variables looks up the value of a variable and whether it is set.
type Variables func(name string) (string, bool)

// interpolate replaces $NAME, ${NAME} and the ${NAME:-default} family, and turns
// $$ into a plain dollar sign. Unset variables become empty and are reported
// through missing.
func interpolate(value string, lookup Variables, missing func(string)) (string, error) {
	if !strings.Contains(value, "$") {
		return value, nil
	}
	var out strings.Builder
	for i := 0; i < len(value); {
		if value[i] != '$' {
			out.WriteByte(value[i])
			i++
			continue
		}
		rest := value[i+1:]
		switch {
		case strings.HasPrefix(rest, "$"):
			out.WriteByte('$')
			i += 2
		case strings.HasPrefix(rest, "{"):
			end := closingBrace(rest)
			if end < 0 {
				return "", fmt.Errorf("unclosed ${ in %q", value)
			}
			replacement, err := expand(rest[1:end], lookup, missing)
			if err != nil {
				return "", err
			}
			out.WriteString(replacement)
			i += end + 2
		default:
			n := nameLength(rest)
			if n == 0 {
				out.WriteByte('$')
				i++
				continue
			}
			text, ok := lookup(rest[:n])
			if !ok {
				missing(rest[:n])
			}
			out.WriteString(text)
			i += n + 1
		}
	}
	return out.String(), nil
}

// closingBrace finds the brace that ends the one text starts with, allowing
// nested expressions such as ${A:-${B}}.
func closingBrace(text string) int {
	depth := 0
	for i, r := range text {
		switch r {
		case '{':
			depth++
		case '}':
			if depth--; depth == 0 {
				return i
			}
		}
	}
	return -1
}

func nameLength(text string) int {
	for i := 0; i < len(text); i++ {
		c := text[i]
		letter := c == '_' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
		if !letter && (i == 0 || c < '0' || c > '9') {
			return i
		}
	}
	return len(text)
}

// expand handles the inside of ${...}.
func expand(expression string, lookup Variables, missing func(string)) (string, error) {
	n := nameLength(expression)
	if n == 0 {
		return "", fmt.Errorf("bad variable ${%s}", expression)
	}
	name, operator := expression[:n], expression[n:]
	value, set := lookup(name)
	if operator == "" {
		if !set {
			missing(name)
		}
		return value, nil
	}
	// With a colon, an empty value counts as unset.
	present := set
	if strings.HasPrefix(operator, ":") {
		present = set && value != ""
		operator = operator[1:]
	}
	if operator == "" {
		return "", fmt.Errorf("bad variable ${%s}", expression)
	}
	argument := operator[1:]
	switch operator[0] {
	case '-':
		if present {
			return value, nil
		}
		return interpolate(argument, lookup, missing)
	case '+':
		if present {
			return interpolate(argument, lookup, missing)
		}
		return "", nil
	case '?':
		if present {
			return value, nil
		}
		if argument == "" {
			argument = "it is required"
		}
		return "", fmt.Errorf("the variable %s is not set: %s", name, argument)
	}
	return "", fmt.Errorf("bad variable ${%s}", expression)
}

// readEnvFile reads KEY=VALUE lines. A missing file is empty.
func readEnvFile(path string) map[string]string {
	file, err := os.Open(path)
	if err != nil {
		return nil
	}
	defer file.Close()
	values := map[string]string{}
	scanner := bufio.NewScanner(file)
	for scanner.Scan() {
		line := strings.TrimSpace(strings.TrimPrefix(strings.TrimSpace(scanner.Text()), "export "))
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		name, value, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		values[strings.TrimSpace(name)] = unquoteEnv(strings.TrimSpace(value))
	}
	return values
}

func unquoteEnv(value string) string {
	if len(value) >= 2 {
		if quote := value[0]; quote == '"' || quote == '\'' {
			if end := strings.IndexByte(value[1:], quote); end >= 0 {
				value = value[1 : end+1]
				if quote == '"' {
					value = strings.NewReplacer(`\n`, "\n", `\"`, `"`, `\\`, `\`).Replace(value)
				}
				return value
			}
		}
	}
	if i := strings.Index(value, " #"); i >= 0 {
		value = strings.TrimSpace(value[:i])
	}
	return value
}

// splitWords splits a command the way a shell would: on spaces, respecting
// quotes and backslashes.
func splitWords(text string) []string {
	var words []string
	var word strings.Builder
	var quote rune
	inWord, escaped := false, false
	for _, r := range text {
		switch {
		case escaped:
			word.WriteRune(r)
			escaped = false
		case r == '\\' && quote != '\'':
			escaped, inWord = true, true
		case quote != 0:
			if r == quote {
				quote = 0
			} else {
				word.WriteRune(r)
			}
		case r == '"' || r == '\'':
			quote, inWord = r, true
		case r == ' ' || r == '\t' || r == '\n':
			if inWord {
				words = append(words, word.String())
				word.Reset()
				inWord = false
			}
		default:
			word.WriteRune(r)
			inWord = true
		}
	}
	if inWord {
		words = append(words, word.String())
	}
	return words
}
