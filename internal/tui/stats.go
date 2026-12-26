package tui

import (
	"fmt"
	"math"
	"sort"
	"strings"
	"time"

	"github.com/pzep1/lazycontainer/internal/containercli"
)

func (m *Model) recordStatHistory(stats []containercli.Stat, now time.Time) {
	if len(stats) == 0 {
		return
	}
	if now.IsZero() {
		now = time.Now()
	}
	if m.statHistory == nil {
		m.statHistory = map[string][]statHistorySample{}
	}
	for _, stat := range stats {
		id := statIdentifier(stat)
		if id == "" {
			continue
		}
		sample, ok := statHistorySampleFromStat(stat, now)
		if !ok {
			continue
		}
		existing := m.statHistory[id]
		if n := len(existing); n > 0 {
			deriveStatRates(&sample, existing[n-1])
		}
		samples := append(existing, sample)
		if len(samples) > maxStatHistorySamples {
			samples = samples[len(samples)-maxStatHistorySamples:]
		}
		m.statHistory[id] = samples
	}
}

// deriveStatRates fills a sample's instantaneous CPU% and network/block
// throughput by differencing its cumulative counters against the previous
// sample. Counters that reset (e.g. a recreated container) yield a negative
// delta and are skipped rather than spiking the graph; intervals shorter than
// minDerivationInterval are skipped for the same reason.
func deriveStatRates(sample *statHistorySample, prev statHistorySample) {
	elapsed := sample.at.Sub(prev.at).Seconds()
	if elapsed < minDerivationInterval.Seconds() {
		return
	}
	if sample.hasCPUTime && prev.hasCPUTime {
		if delta := sample.cpuTimeUsec - prev.cpuTimeUsec; delta >= 0 {
			// cpuTimeUsec is microseconds of CPU time; elapsed*1e6 is the wall-clock
			// microseconds in the interval, so the ratio is core-seconds per second.
			sample.cpuPercent = delta / (elapsed * 1e6) * 100
			sample.hasCPU = true
		}
	}
	if sample.hasNetTotal && prev.hasNetTotal {
		receive, send := sample.receiveTotal-prev.receiveTotal, sample.sendTotal-prev.sendTotal
		if receive >= 0 && send >= 0 {
			sample.receiveRate, sample.sendRate = receive/elapsed, send/elapsed
			sample.hasNetwork = true
		}
	}
	if sample.hasBlkTotal && prev.hasBlkTotal {
		read, write := sample.readTotal-prev.readTotal, sample.writeTotal-prev.writeTotal
		if read >= 0 && write >= 0 {
			sample.readRate, sample.writeRate = read/elapsed, write/elapsed
			sample.hasBlock = true
		}
	}
}
func (m *Model) pruneStatHistory(containers []containercli.Container) {
	if len(m.statHistory) == 0 || len(containers) == 0 {
		return
	}
	known := make(map[string]struct{}, len(containers))
	for _, container := range containers {
		if name := strings.TrimSpace(container.Name()); name != "" {
			known[name] = struct{}{}
		}
		if id := strings.TrimSpace(container.ID); id != "" {
			known[id] = struct{}{}
		}
	}
	for id := range m.statHistory {
		if _, ok := known[id]; ok {
			continue
		}
		matchesContainer := false
		for knownID := range known {
			if strings.Contains(id, knownID) || strings.Contains(knownID, id) {
				matchesContainer = true
				break
			}
		}
		if !matchesContainer {
			delete(m.statHistory, id)
		}
	}
}
func statIdentifier(stat containercli.Stat) string {
	for _, key := range []string{"id", "ID", "container", "Container", "containerID", "containerId", "name", "Name"} {
		value, ok := stat[key]
		if !ok {
			continue
		}
		id := strings.TrimSpace(fmt.Sprint(value))
		if id != "" {
			return id
		}
	}
	return ""
}
func statHistorySampleFromStat(stat containercli.Stat, now time.Time) (statHistorySample, bool) {
	sample := statHistorySample{at: now}
	if cpuUsec, ok := statNumber(stat, "cpuUsageUsec"); ok {
		// Apple reports a cumulative CPU-time counter; deriveStatRates turns it
		// into a live percentage. Any cpuPercent field present alongside it is
		// ignored, since some runtimes zero-fill it (a literal 0 would otherwise
		// masquerade as a real reading and pin the graph to 0%).
		sample.cpuTimeUsec = cpuUsec
		sample.hasCPUTime = true
		// Recent releases also report a ready-made ratio. It is averaged over two
		// seconds, so it only fills in until a finer delta can be derived.
		if ratio, ok := statNumber(stat, "cpuUtilization"); ok {
			sample.cpuPercent = ratio * 100
			sample.hasCPU = true
		}
	} else if cpuPercent, ok := firstStatNumber(stat, "cpuPercent", "cpuPercentage", "cpuPercentUsage"); ok {
		// No cumulative counter: trust a ready-made percentage (non-Apple runtimes).
		sample.cpuPercent = cpuPercent
		sample.hasCPU = true
	}
	if memory, ok := statNumber(stat, "memoryUsageBytes"); ok {
		sample.memoryBytes = memory
		sample.memoryLimit, _ = statNumber(stat, "memoryLimitBytes")
		sample.hasMemory = true
	}
	rx, hasRx := statNumber(stat, "networkRxBytes")
	tx, hasTx := statNumber(stat, "networkTxBytes")
	if hasRx || hasTx {
		sample.receiveTotal, sample.sendTotal = rx, tx
		sample.hasNetTotal = true
	}
	read, hasRead := statNumber(stat, "blockReadBytes")
	write, hasWrite := statNumber(stat, "blockWriteBytes")
	if hasRead || hasWrite {
		sample.readTotal, sample.writeTotal = read, write
		sample.hasBlkTotal = true
	}
	return sample, sample.hasCPU || sample.hasCPUTime || sample.hasMemory || sample.hasNetTotal || sample.hasBlkTotal
}

// latestStatSample returns the most recently recorded sample for a container.
func (m Model) latestStatSample(containerID string) (statHistorySample, bool) {
	samples := m.statHistoryForContainer(containerID)
	if len(samples) == 0 {
		return statHistorySample{}, false
	}
	return samples[len(samples)-1], true
}

// derivedCPUPercent returns the latest live CPU% for a container once enough
// samples exist to difference the cumulative CPU-time counter.
func (m Model) derivedCPUPercent(containerID string) (float64, bool) {
	if sample, ok := m.latestStatSample(containerID); ok && sample.hasCPU {
		return sample.cpuPercent, true
	}
	return 0, false
}

// withDerivedCPU returns a shallow copy of a raw stat with the live CPU% folded
// in, so the existing formatter renders the derived percentage instead of the
// meaningless cumulative CPU-time counter.
func withDerivedCPU(stat containercli.Stat, percent float64) containercli.Stat {
	clone := make(containercli.Stat, len(stat)+1)
	for key, value := range stat {
		clone[key] = value
	}
	clone["cpuPercent"] = percent
	return clone
}
func firstStatNumber(stat containercli.Stat, keys ...string) (float64, bool) {
	for _, key := range keys {
		if value, ok := statNumber(stat, key); ok {
			return value, true
		}
	}
	return 0, false
}
func statNumber(stat containercli.Stat, key string) (float64, bool) {
	value, ok := stat[key]
	if !ok {
		return 0, false
	}
	switch v := value.(type) {
	case float64:
		return v, true
	case float32:
		return float64(v), true
	case int:
		return float64(v), true
	case int64:
		return float64(v), true
	case int32:
		return float64(v), true
	case jsonNumber:
		number, err := v.Float64()
		return number, err == nil
	default:
		return 0, false
	}
}
func (m Model) statHistoryForContainer(containerID string) []statHistorySample {
	if len(m.statHistory) == 0 || strings.TrimSpace(containerID) == "" {
		return nil
	}
	if samples := m.statHistory[containerID]; len(samples) > 0 {
		return samples
	}
	keys := make([]string, 0, len(m.statHistory))
	for key := range m.statHistory {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	for _, key := range keys {
		if strings.Contains(key, containerID) || strings.Contains(containerID, key) {
			return m.statHistory[key]
		}
	}
	return nil
}
func historyValues(samples []statHistorySample, valueFor func(statHistorySample) (float64, bool)) ([]float64, bool) {
	values := make([]float64, 0, len(samples))
	for _, sample := range samples {
		value, ok := valueFor(sample)
		if !ok {
			continue
		}
		values = append(values, value)
	}
	return values, len(values) > 0
}
func statMatches(stat containercli.Stat, containerID string) bool {
	if containerID == "" {
		return false
	}
	for _, key := range []string{"id", "ID", "container", "Container", "containerID", "containerId", "name", "Name"} {
		value, ok := stat[key]
		if !ok {
			continue
		}
		if strings.Contains(fmt.Sprint(value), containerID) || strings.Contains(containerID, fmt.Sprint(value)) {
			return true
		}
	}
	return false
}

// statsLines lays out the Stats tab: four live charts and the figures that do not
// need one. Charts sit in two columns when there is room for both.
func (m Model) statsLines(width int, height int) []string {
	container, ok := m.focusedContainer()
	if !ok {
		return []string{mutedStyle.Render("No container yet.")}
	}
	if container.State() != "running" {
		return []string{mutedStyle.Render("Stats appear while the container is running.")}
	}
	samples := m.statHistoryForContainer(container.Name())
	if len(samples) == 0 {
		return []string{mutedStyle.Render("Measuring…")}
	}
	last := samples[len(samples)-1]
	series := func(value func(statHistorySample) (float64, bool)) []float64 {
		values, _ := historyValues(samples, value)
		return values
	}

	wide := width >= 72
	const gap = 5
	chartWidth := width
	if wide {
		chartWidth = (width - gap) / 2
	}
	rows := 2
	if !wide {
		rows = 4
	}
	// Each chart has a heading and a blank line under it; the last lines are the
	// figures.
	chartHeight := clamp((height-3)/rows-2, 3, 12)

	receive := series(func(s statHistorySample) (float64, bool) { return s.receiveRate, s.hasNetwork })
	send := series(func(s statHistorySample) (float64, bool) { return s.sendRate, s.hasNetwork })
	read := series(func(s statHistorySample) (float64, bool) { return s.readRate, s.hasBlock })
	write := series(func(s statHistorySample) (float64, bool) { return s.writeRate, s.hasBlock })

	cpuBlock, memoryBlock := m.loadBlocks(container, chartWidth, chartHeight)
	networkBlock := pairedBlock("network", "↓", "↑", receive, send, theme.Receive, theme.Send, chartWidth, chartHeight)
	diskBlock := pairedBlock("disk", "read", "write", read, write, theme.Disk, theme.Memory, chartWidth, chartHeight)

	var lines []string
	if wide {
		lines = append(lines, sideBySide(cpuBlock, memoryBlock, chartWidth, gap)...)
		lines = append(lines, "")
		lines = append(lines, sideBySide(networkBlock, diskBlock, chartWidth, gap)...)
	} else {
		for i, block := range [][]string{cpuBlock, memoryBlock, networkBlock, diskBlock} {
			if i > 0 {
				lines = append(lines, "")
			}
			lines = append(lines, block...)
		}
	}
	figures := []string{}
	add := func(label string, value string) {
		figures = append(figures, mutedStyle.Render(label+" ")+textStyle.Render(value))
	}
	for _, stat := range m.stats {
		if statMatches(stat, container.Name()) {
			if processes, ok := firstStatNumber(stat, "numProcesses", "pids"); ok {
				add("processes", fmt.Sprintf("%.0f", processes))
			}
			break
		}
	}
	if last.hasNetTotal {
		add("received", compactBytes(last.receiveTotal))
		add("sent", compactBytes(last.sendTotal))
	}
	if last.hasBlkTotal {
		add("read", compactBytes(last.readTotal))
		add("written", compactBytes(last.writeTotal))
	}
	lines = append(lines, "")
	return append(lines, flowItems(figures, "   ", width)...)
}

// loadBlocks is the CPU and memory charts for a running container.
func (m Model) loadBlocks(container containercli.Container, width int, height int) ([]string, []string) {
	samples := m.statHistoryForContainer(container.Name())
	cpu, _ := historyValues(samples, func(s statHistorySample) (float64, bool) { return s.cpuPercent, s.hasCPU })
	memory, _ := historyValues(samples, func(s statHistorySample) (float64, bool) { return s.memoryBytes, s.hasMemory })
	cpuNow, memoryNow := "–", "–"
	if len(cpu) > 0 {
		cpuNow = fmt.Sprintf("%.1f%%", cpu[len(cpu)-1])
	}
	if len(memory) > 0 {
		memoryNow = compactBytes(memory[len(memory)-1])
	}
	limit := float64(container.Configuration.Resources.MemoryInBytes)
	if limit == 0 && len(samples) > 0 {
		limit = samples[len(samples)-1].memoryLimit
	}
	if limit > 0 {
		memoryNow += mutedStyle.Render(" of " + compactBytes(limit))
	}
	cpuScale := niceCeil(max(peak(cpu), 10))
	memoryScale := niceByteCeil(max(peak(memory)*1.2, 1<<20))
	return chartBlock("cpu", cpuNow, fmt.Sprintf("%.0f%%", cpuScale), areaChart(cpu, width, height, cpuScale, tintRamp(m.colorOf(container.Name()))), width),
		chartBlock("memory", memoryNow, compactBytes(memoryScale), areaChart(memory, width, height, memoryScale, tintRamp(theme.Memory)), width)
}

// pairedBlock draws two rates one above the other on a shared scale, so they can
// be compared.
func pairedBlock(title string, firstLabel string, secondLabel string, first []float64, second []float64, firstColor string, secondColor string, width int, height int) []string {
	scale := niceByteCeil(max(peak(first), peak(second), 1024))
	latest := func(values []float64) string {
		if len(values) == 0 {
			return "0 B/s"
		}
		return compactBytes(values[len(values)-1]) + "/s"
	}
	current := lipglossFg(firstColor).Render(firstLabel) + " " + strongStyle.Render(latest(first)) + "  " +
		lipglossFg(secondColor).Render(secondLabel) + " " + strongStyle.Render(latest(second))
	upper := (height + 1) / 2
	body := areaChart(first, width, upper, scale, tintRamp(firstColor))
	body = append(body, areaChart(second, width, max(height-upper, 1), scale, tintRamp(secondColor))...)
	return chartBlock(title, current, compactBytes(scale)+"/s", body, width)
}

// niceCeil rounds up to 1, 2, 2.5 or 5 times a power of ten, so an axis changes
// rarely and lands on a round number when it does.
func niceCeil(value float64) float64 {
	if value <= 0 {
		return 1
	}
	base := math.Pow(10, math.Floor(math.Log10(value)))
	for _, step := range []float64{1, 2, 2.5, 5} {
		if value <= step*base {
			return step * base
		}
	}
	return 10 * base
}

// niceByteCeil does the same within the value's own unit (KB, MB, GB).
func niceByteCeil(value float64) float64 {
	unit := 1.0
	for value/unit >= 1024 && unit < 1<<40 {
		unit *= 1024
	}
	return niceCeil(value/unit) * unit
}

// flowItems joins items into as many lines as they need.
func flowItems(items []string, separator string, width int) []string {
	var lines []string
	line := ""
	for _, item := range items {
		if line != "" && cellWidth(line)+cellWidth(separator)+cellWidth(item) > width {
			lines = append(lines, line)
			line = ""
		}
		if line != "" {
			line += separator
		}
		line += item
	}
	if line != "" {
		lines = append(lines, line)
	}
	return lines
}
