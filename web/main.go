//go:build js

// Command web is boxcrane for a browser, on the demo containers. The page calls
// boxcraneStart, and gets back functions to pass on keys, clicks and sizes.
// Build it with web/build.sh.
package main

import (
	"context"
	"image"
	"syscall/js"
	"time"

	"github.com/pzep1/boxcrane/internal/demo"
	"github.com/pzep1/boxcrane/internal/tui"
)

func main() {
	js.Global().Set("boxcraneStart", js.FuncOf(func(_ js.Value, args []js.Value) any {
		return start(args[0])
	}))
	js.Global().Call("dispatchEvent", js.Global().Get("Event").New("boxcrane-ready"))
	select {}
}

// start runs one session. options has frame(pixels, width, height), which draws,
// and quit(), which is called when the person leaves.
func start(options js.Value) js.Value {
	now := time.Now()
	clock := now.Add(-70 * time.Second)
	pretending := true
	client := demo.NewAt(func() time.Time {
		if pretending {
			return clock
		}
		return time.Now()
	})
	player := tui.NewPlayer(client, tui.Options{Theme: "harbor", LoadProject: demo.Project, LoadActivity: demo.Activity, StartInYard: options.Get("yard").Truthy()})
	player.History(clock, now, func(t time.Time) { clock = t })
	pretending = false

	ctx, cancel := context.WithCancel(context.Background())
	var pixels js.Value
	size := 0
	go func() {
		player.Run(ctx, func(picture *image.RGBA) {
			if len(picture.Pix) != size {
				size = len(picture.Pix)
				pixels = js.Global().Get("Uint8ClampedArray").New(size)
			}
			js.CopyBytesToJS(pixels, picture.Pix)
			options.Call("frame", pixels, picture.Rect.Dx(), picture.Rect.Dy())
		})
		if ctx.Err() == nil { // the person quit, the page did not
			options.Call("quit")
		}
		cancel()
	}()

	session := js.Global().Get("Object").New()
	set := func(name string, do func(args []js.Value)) {
		session.Set(name, js.FuncOf(func(_ js.Value, args []js.Value) any {
			do(args)
			return nil
		}))
	}
	set("key", func(a []js.Value) { player.Key(a[0].String()) })
	set("click", func(a []js.Value) { player.Click(a[0].Int(), a[1].Int()) })
	set("wheel", func(a []js.Value) { player.Wheel(a[0].Int(), a[1].Int(), a[2].Bool()) })
	set("resize", func(a []js.Value) { player.Resize(a[0].Int(), a[1].Int(), a[2].Float(), a[3].Float()) })
	set("stop", func([]js.Value) { cancel() })
	return session
}
