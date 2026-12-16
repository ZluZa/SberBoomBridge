<!-- impeccable:product-schema 1 -->
# SberBoom Bridge

## Platform
Local web app for macOS. Russian interface. Python, aiohttp and browser JavaScript.

## Users
The owner of several SberBoom speakers checks rooms and active connections first, then controls audio for a selected device.

## Product Purpose
Monitor discovery and playback, route sources, tune audio, and send spoken responses. Prepare for a future Home Assistant server.

## Positioning
A private home control panel on the Mac.

## Operating Context
A speaker can already carry TV sound. Direct playback can interrupt the TV. Home Assistant is optional.

## Capabilities and Constraints
Show the actual scope of observations. Avoid accidental source changes. Keep sign-in data in memory. Microphone research is separate.

## Evidence on Hand
Bonjour in speakers.py, receiver.py for AirPlay, bridge.py for SberCast. No telemetry for independent TV playback.

## Product Principles
Rooms first. Identify the target before sending audio. Distinguish discovery, verified connections and stream activity.
