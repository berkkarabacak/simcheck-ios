# SimCheck iOS

A minimal Capacitor integration harness for iPhone Simulator on macOS. The sample verifies an accessible label, taps a control with Appium's XCUITest driver, checks the next screen, captures screenshots and starts a second check with Maestro.

## Run

Use GitHub Actions → Simulator integration → Run workflow with the bundled example checked. Only the repository owner can dispatch on main. The job uses a standard macOS runner and publishes no artifacts. No Apple signing identity is required. The local equivalent is `python3 simcheck.py` with Python 3.12, Xcode and an iOS Simulator runtime, Node 24, Appium with XCUITest, and Maestro on PATH. See the workflow for versions.

## Integration fixture protocol

The generated iOS test host constrains the Capacitor view to UIKit's safe area on all four edges. This is intended for web content with fixed headers and controls. It changes only the generated SceneDelegate. Check edge-to-edge designs against their own production wrapper separately.

The hosted workflow downloads Appium's WebDriverAgent 17.3.1 simulator package for the runner architecture, checks its SHA-256 and launches it via the [preinstalled WDA option](https://appium.github.io/appium-xcuitest-driver/latest/guides/run-prebuilt-wda/). This avoids compiling a second Xcode project while the device is already running. Local runs retain the default XCUITest configuration. The foreground bundle must match the app before and after the interaction.

The hosted simulator allows four minutes for a cold WebDriverAgent launch. Session creation retries once only when Appium explicitly rejects it because the preinstalled agent timed out. Each attempt may take ten minutes, because a slow Mac needs several minutes of preparation before the launch limit starts. The Appium command idle timeout is 600 seconds. It covers a 165-second simulator screenshot and the wait of up to 420 seconds for one scenario decision. Network errors and failed UI checks propagate immediately. The workflow has a 55-minute limit.

The default target is the latest available iOS runtime on macOS 26. Select the iOS 18 option to exercise the older runtime on macOS 15. Select Intel to check the x86_64 build on either version. Run the portable tests with `python -B -m unittest test_simcheck`.

For a private compatibility test, uncheck the example and supply a short-lived mTLS client identity through the SIMCHECK_CHANNEL repository secret. Its value is base64-encoded JSON with host, port, ca (PEM root), and identity (client certificate and private key PEM). Never provide a production credential. Only use synthetic, reviewed fixtures.

- GET /input returns JSON with config (Capacitor appId and appName), files (simple asset filenames mapped to base64), path (an initial route), label (starting text), button (target label) and expected (result text).
- Set the optional `requireTimeChoice` boolean for a time picker that loads asynchronously. The result tree must contain both the expected label and a visible, enabled switch whose label ends with a 24-hour time (HH:MM). The example does not require this check.
- With `visualChoice` enabled on an authenticated test, the runner sends two decision frames and one verification frame to the test endpoint via `POST /observe`. Each contains the run ID, turn number, XML and base64 PNG. For turns 1 and 2, `GET /decision/{run}/{turn}` returns 204 while pending and 200 with the SHA-256 hex digest of an eligible switch label when ready. The integration can select a visible option followed by a time. Coordinates come from the foreground application and must match a fresh snapshot. The test checks the selected state before running Maestro. No general desktop input or executable commands are accepted.
- GET /site plus a relative path serves the isolated example website to the simulator's loopback origin. A scenario fixture can optionally define one exact `lookupPath` for a read-only JSON search. Only this path accepts a JSON POST (up to 8 KiB). The bridge sends its body to the fixed `/lookup` handler without any destination, headers or credentials. A fixture must explicitly implement that read-only operation. Other POSTs are blocked.
- The optional authenticated `scenario` mode uses the same observation endpoints for up to 12 frames. Each decision is a fixed SHA-256 scenario binding followed by a colon and `tap:<digest>`, `swipe_up`, `swipe_down`, `wait`, `pass`, `fail` or `stop`. Tap digests cover the exact element tag, newline and label. The driver checks uniqueness, visibility, enabled state, bounds, app identity and fresh position before acting. No raw coordinates, keyboard input or arbitrary driver commands come from the endpoint. The private receipt includes a `scenario.json` manifest of frame hashes and actions. A pass still requires the Maestro relaunch check.
- POST /result receives JSON containing run, ok, events and files (base64 evidence) and returns 201. The private endpoint controls evidence retention. Logs and screenshots can contain sensitive application data.

The bundled example has no external endpoint. The harness does not check out private repositories or offer interactive access to the CI host. Each workflow tests a fresh build and disposes of its simulator.
