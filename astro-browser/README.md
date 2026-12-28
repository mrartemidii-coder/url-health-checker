# ASTRO Browser on Render Free

Private Telegram Mini App browser. The gateway validates Telegram owner identity and issues a 90-second signed, single-use stream ticket. The Render endpoint checks the gateway Origin and ticket, then streams JPEG frames with client acknowledgement to bound delay. It never exposes CDP or receives the Telegram bot token.

Touch taps click; vertical gestures scroll; the keyboard button opens the device keyboard. Commands are sent over the authenticated WebSocket, rather than the gateway screenshot queue. Target up to 3 frames per second, depending on network and CPU. During recording the display stream slows to reduce CPU load. Ten-second silent recordings are delivered to the owner via the gateway.

Run as the Dockerfile's nonroot pwuser with Chromium sandbox enabled. ASTRO_BROWSER_CONFIG is a secret, never committed. Free instances sleep when idle, and wake on actual Mini App requests; cold starts can take about a minute. There is no continuous uptime or zero-latency guarantee. Streaming consumes the Render bandwidth allowance. No paid resources are declared.
