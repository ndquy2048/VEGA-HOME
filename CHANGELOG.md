# VEGA HOME releases

## 2.1.6 — Card identity and gesture stability

- Resolve visible and returning device cards by room and entity when configuration changes while the popup covers the grid.
- Keep brightness gestures active through resize events that leave the slider track in place.
- Use the release position on the color wheel, restore the prior selection on cancel, and retain the last valid sample on capture loss.
- Resolve memory field lists when configuration loads and preserve last-on values from in-place Home Assistant updates.

## 2.1.5 — Dashboard and popup performance

- Update device cards when their displayed state changes. Keep the lifted card and the dashboard in sync during the popup return.
- Reuse the original tile for the return and focus handoff when it still belongs to the current view. Continue the animation through resize events with unchanged viewport geometry.
- Coalesce color-wheel movement to one update per frame and apply the final sample if the gesture ends before the next frame.
- Refresh Startup and image-helper labels when their settings are visible, retain the screen-off timer across unchanged HA updates, and consolidate device-memory writes from the same command.
- Preserve saved room icons while the MDI catalog loads.

## 2.1.4 — Dimmer controls and clipped-card transitions

- Integrate the original MDI power icon into brightness-only sliders, with independent power and brightness input, remembered brightness, and an empty OFF fill.
- Preserve climate card number typography across the morph stage and the dashboard.
- Morph partially visible cards using their full geometry and a separate rectangular clip for the shell, controls and glyph. Preserve glass sampling and scroll position.
- Add visual endpoint, input isolation and partial-scroll regression cases. Keep wallpaper timing, device services, saved configuration and idle behavior unchanged.

## 2.1.3 — Continuous device glyph morph

- Move the original MDI glyph between compatible device-card and popup slots on the existing Surface timeline, retaining native controls and matching badge/thumbnail geometry.
- Preserve rotor identity and phase across the handoff; retain the wallpaper pacing and background animation policy introduced in 2.1.2.
- Restore the source glyph when a color view or decoded artwork has no matching destination.
- Reduce repeated rotor-map pruning and unchanged icon-template generation. Extend real-MDI geometry, pixel, identity and lifecycle regression coverage.

## 2.1.2 — Perceptual popup pacing and rotor handoff

- Tune wallpaper and tint visibility against card geometry in both directions, retaining the stable fixed-radius wallpaper cover.
- Keep dashboard and lifted-card animations running until the outward morph completes; resume them behind the opaque cover before Home is revealed.
- Add rendered-pixel pacing and CSS/WAAPI rotor handoff regression tests. Preserve existing device controls, layout, idle timers and configuration.

## 2.1.1 — Stable wallpaper and card compositing

- Render wallpaper blur on a persistent, fixed-radius cover and animate only its opacity, keeping dashboard glass materials stable throughout popup transitions.
- Preserve the original card and its complete glass/gradient material when expanding and returning. Prepare changed device states before revealing Home.
- Align the clipping of binary and brightness-only controls with the moving card and avoid unnecessary geometry animations.
- Retain synchronized motion, background animation suspension, all device controls, and the 60-second popup inactivity/automatic lock coordination.
- Extend browser regression coverage for wallpaper edges, card material continuity, clipping and state changes during popup use.

## 2.1.0 — Original-card morph and wallpaper isolation

- The selected device card itself expands into the device or media control surface and returns to its grid slot. A non-interactive slot preserves layout; existing popup controls and service handlers remain in place.
- Synchronize card geometry, dashboard visibility and wallpaper blur using one animation timeline. Pause background CSS and Web Animations API motion while device controls are shown, and render only the blurred wallpaper behind them.
- Show the actual brightness percentage on active dimmable light tiles, and actual speed percentage or preset on active fan tiles. Preserve binary state labels and other device semantics.
- Add original-node, background-animation suspension, media return and status-label regression tests. Retain the 60-second popup inactivity and lock coordination behavior.

## 2.0.4 — Popup motion and rendering stability

- Coordinate popup transitions and background blur through a shared visual lifecycle. Animate the card surface separately from the controls, with reduced-motion support.
- Improve iOS direct dashboard blur transitions and isolate nested glass effects while the popup is open.
- Keep brightness preview separate from Home Assistant acknowledgements and guard delayed commands, pointer cancellation and power-off confirmations.
- Preserve the 60-second popup timeout, lock/background timing, device layouts and existing configuration.
- Expand browser regression tests for transitions, held sliders and confirmation identity.

## 2.0.3 — Unified popup inactivity

- Close all VEGA popups and context menus after 60 seconds without user interaction.
- Suspend the automatic lock timer while any popup is open; restart it after the final popup closes.
- Keep unsaved editor drafts uncommitted and allow an ongoing save to finish.
- Preserve existing popup visuals and device controls.

## 2.0.2 — iOS light popup and device editing

- Use a direct dashboard blur for iOS dimmer popups instead of live backdrop sampling.
- Enable quick removal of devices from Home using their owning room.
- Close idle device editors after 30 seconds without saving drafts.

## 2.0.1 — Popup compositing stability

- Restore the shared blurred background for dimmable-light popups on iPhone/iPad.
- Render the brightness fill as an isolated, transform-driven layer so dragging does not resize or repaint the slider surface.
- Keep the latest brightness intent visible while a prior Home Assistant service command is still in flight.
- Retain all device, camera, climate, speaker and settings layouts and saved configuration formats.
- Update asset cache identifiers to prevent stale frontend resources after upgrading.

## 2.0.0 — VEGA HOME 2 release milestone

- Start the VEGA HOME 2 release series from the fully verified 1.0.2 source.
- Keep the Apple Home-inspired interface, iOS light-popup stability fix, device controls, and existing settings unchanged.
- Update integration version metadata, displayed version labels, all 65 frontend language packs, and frontend asset cache identifiers to 2.0.0.
- No new features, breaking changes, or configuration migration are introduced by this version-only release.

## 1.0.2 — iOS light popup stability

- Avoid iOS WebKit background flicker when controlling a light brightness slider by using a stable tinted modal underlay rather than sampling multiple backdrop-blur layers.
- Preserve the existing blurred-glass modal appearance for non-iOS platforms and other popup types.
- No changes to light service commands, layouts, settings, or saved configurations.
- Updated displayed version labels and frontend cache identifier to 1.0.2.

## 1.0.1 — Documentation and release metadata

- Removed the oversized logo image from the repository introduction.
- Rewrote the feature overview to clarify Apple Home-inspired styling, independence from HomeKit, touch and compact-display support, wall panels, and media player features.
- Removed the separate Vietnamese installation guide from the public repository (the VEGA HOME user interface remains multilingual).
- Updated integration version metadata, displayed version labels, and frontend cache identifier to 1.0.1.
- No device-control, popup, or dashboard behavior changes.

## 1.0.0 — Initial public release

- VEGA HOME dashboard integration for Home Assistant.
- Room-based device, media, scene, automation and camera controls.
- Configurable appearance, language and optional lock screen.
