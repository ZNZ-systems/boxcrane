// Command media draws the pictures in the README from the demo fleet. Run it
// after changing how something looks:
//
//	go run ./tools/media
//
// It needs ffmpeg for the video.
package main

import (
	"errors"
	"fmt"
	"image"
	"image/color"
	"image/gif"
	"os"
	"os/exec"
	"path/filepath"
	"time"

	"github.com/pzep1/boxcrane/internal/demo"
	"github.com/pzep1/boxcrane/internal/tui"
)

const (
	columns, rows = 132, 38
	cellW, cellH  = 10, 21 // the recording
	scale         = 1.8    // stills are sharper than that
	fps           = 12
)

type scene struct {
	studio *tui.Studio
	now    time.Time
}

func newScene() *scene { return newSceneOf(columns, rows) }

func newSceneOf(columns, rows int) *scene {
	s := &scene{now: time.Now()}
	client := demo.New()
	client.Now = func() time.Time { return s.now }
	s.studio = tui.NewStudio(client, tui.Options{Theme: "harbor", LoadProject: demo.Project, LoadActivity: demo.Activity}, columns, rows, s.now)
	s.run(70 * time.Second) // fill the charts
	return s
}

func (s *scene) step(d time.Duration) {
	s.now = s.now.Add(d)
	s.studio.Advance(d)
}

func (s *scene) run(d time.Duration) {
	for ; d > 0; d -= time.Second {
		s.step(time.Second)
	}
}

func (s *scene) still(path string) error {
	file, err := os.Create(path)
	if err != nil {
		return err
	}
	defer file.Close()
	return s.studio.WritePNG(file, cellW*scale, cellH*scale)
}

func main() {
	if err := run(filepath.Join("docs", "media")); err != nil {
		fmt.Fprintln(os.Stderr, "media:", err)
		os.Exit(1)
	}
}

func run(dir string) error {
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	s := newScene()
	if err := s.still(filepath.Join(dir, "overview.png")); err != nil {
		return err
	}
	s.studio.Press("down", "down", "down", "down") // the agent's sandbox
	s.run(2 * time.Second)
	if err := s.still(filepath.Join(dir, "sandbox.png")); err != nil {
		return err
	}
	if err := record(filepath.Join(dir, "yard.gif")); err != nil {
		return err
	}
	if err := previewCard(filepath.Join(dir, "card.png")); err != nil {
		return err
	}
	return video(filepath.Join(dir, "boxcrane.mp4"))
}

// previewCard is what a link to the website looks like when shared: 1200 by 630.
func previewCard(path string) error {
	s := newSceneOf(120, 30)
	s.studio.Press("y")
	s.run(3 * time.Second)
	file, err := os.Create(path)
	if err != nil {
		return err
	}
	defer file.Close()
	return s.studio.WritePNG(file, cellW, cellH)
}

// video films the Yard, then the sandbox of an agent, for the website.
func video(path string) error {
	const (
		rate          = 30
		width, height = 1920, 1056
	)
	encode := exec.Command("ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgba",
		"-s", fmt.Sprintf("%dx%d", width, height), "-r", fmt.Sprint(rate), "-i", "-",
		"-vf", "pad=1920:1080:0:12:black,format=yuv420p", "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-movflags", "+faststart", path)
	encode.Stderr = os.Stderr
	frames, err := encode.StdinPipe()
	if err != nil {
		return err
	}
	if err := encode.Start(); err != nil {
		return err
	}
	s := newSceneOf(128, 33)
	for _, shot := range []struct {
		key     string
		seconds float64
	}{{"y", 4.2}, {"right", 0.55}, {"right", 0.55}, {"right", 0.55}, {"right", 2.4}, {"enter", 4.6}, {"y", 3.4}} {
		s.studio.Press(shot.key)
		for range int(shot.seconds * rate) {
			s.step(time.Second / rate)
			picture, err := s.studio.Picture(15, 32)
			if err != nil {
				return err
			}
			if _, err := frames.Write(picture.Pix); err != nil {
				return err
			}
		}
	}
	return errors.Join(frames.Close(), encode.Wait())
}

// record films the Yard: stacks landing, the crane moving, a container starting.
func record(path string) error {
	s := newScene()
	var frames []*image.RGBA
	film := func(seconds float64) error {
		for range int(seconds * fps) {
			s.step(time.Second / fps)
			picture, err := s.studio.Picture(cellW, cellH)
			if err != nil {
				return err
			}
			frames = append(frames, picture.RGBA)
		}
		return nil
	}
	for _, shot := range []struct {
		keys    []string
		seconds float64
	}{
		{nil, 1.2}, {[]string{"y"}, 3.4}, {[]string{"right"}, 0.7}, {[]string{"right"}, 1.4}, {[]string{"right", "right"}, 2.2},
		{[]string{"right"}, 1.2}, {[]string{"enter"}, 1.6},
	} {
		s.studio.Press(shot.keys...)
		if err := film(shot.seconds); err != nil {
			return err
		}
	}
	return writeGIF(path, frames)
}

// writeGIF stores only what changed from one frame to the next.
func writeGIF(path string, frames []*image.RGBA) error {
	counts := map[color.RGBA]int{}
	for i := 0; i < len(frames); i += 6 {
		for p := 0; p < len(frames[i].Pix); p += 4 {
			counts[color.RGBA{frames[i].Pix[p], frames[i].Pix[p+1], frames[i].Pix[p+2], 255}]++
		}
	}
	palette := color.Palette{color.RGBA{}} // index 0 means "same as before"
	for len(palette) < 256 && len(counts) > 0 {
		var best color.RGBA
		most := 0
		for c, n := range counts {
			if n > most {
				best, most = c, n
			}
		}
		delete(counts, best)
		palette = append(palette, best)
	}
	nearest := map[color.RGBA]uint8{}
	index := func(c color.RGBA) uint8 {
		if i, ok := nearest[c]; ok {
			return i
		}
		i := uint8(palette[1:].Index(c) + 1)
		nearest[c] = i
		return i
	}

	out := gif.GIF{Config: image.Config{ColorModel: palette, Width: frames[0].Rect.Dx(), Height: frames[0].Rect.Dy()}}
	var previous []uint8
	for _, frame := range frames {
		full := make([]uint8, len(frame.Pix)/4)
		for i := range full {
			full[i] = index(color.RGBA{frame.Pix[i*4], frame.Pix[i*4+1], frame.Pix[i*4+2], 255})
		}
		width := frame.Rect.Dx()
		changed := image.Rectangle{}
		for i, value := range full {
			if previous == nil || previous[i] != value {
				changed = changed.Union(image.Rect(i%width, i/width, i%width+1, i/width+1))
			}
		}
		if changed.Empty() {
			changed = image.Rect(0, 0, 1, 1)
		}
		picture := image.NewPaletted(changed, palette)
		for y := changed.Min.Y; y < changed.Max.Y; y++ {
			for x := changed.Min.X; x < changed.Max.X; x++ {
				if i := y*width + x; previous == nil || previous[i] != full[i] {
					picture.SetColorIndex(x, y, full[i])
				}
			}
		}
		previous = full
		out.Image = append(out.Image, picture)
		out.Delay = append(out.Delay, 100/fps)
		out.Disposal = append(out.Disposal, gif.DisposalNone)
	}
	file, err := os.Create(path)
	if err != nil {
		return err
	}
	defer file.Close()
	return gif.EncodeAll(file, &out)
}
