export function formatTimestampMs(ms: number): string {
	const safe = Math.max(0, Math.round(ms))
	const totalSeconds = Math.floor(safe / 1000)
	const hours = Math.floor(totalSeconds / 3600)
	const minutes = Math.floor((totalSeconds % 3600) / 60)
	const seconds = totalSeconds % 60
	const millis = safe % 1000
	if (hours > 0) {
		return `${hours}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}.${String(millis).padStart(3, '0')}`
	}
	return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}.${String(millis).padStart(3, '0')}`
}

export function isCjkOrFullwidth(ch: string): boolean {
	const code = ch.charCodeAt(0)
	return (
		(code >= 0x4e00 && code <= 0x9fff) ||
		(code >= 0x3400 && code <= 0x4dbf) ||
		(code >= 0x3000 && code <= 0x303f) ||
		(code >= 0x3040 && code <= 0x30ff) ||
		(code >= 0xac00 && code <= 0xd7af) ||
		(code >= 0xff00 && code <= 0xffef)
	)
}

export function visualWidthUnits(text: string): number {
	let units = 0
	for (const ch of text) {
		units += isCjkOrFullwidth(ch) ? 2.1 : 1
	}
	return units
}

export function analyzeCueConstraints(text: string, startMs: number, endMs: number) {
	const durationMs = endMs - startMs
	const widthUnits = visualWidthUnits(text.trim())
	const durationOverflow = durationMs < 1000 || durationMs > 8000
	const widthOverflow = widthUnits > 84
	return {
		durationMs,
		widthUnits: Math.round(widthUnits * 10) / 10,
		cjkApprox: Math.round((widthUnits / 2.1) * 10) / 10,
		durationOverflow,
		widthOverflow,
	}
}
