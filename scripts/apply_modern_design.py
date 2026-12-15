"""
Astra Assistant — UI Modernization, Animations & Holographic Logo Integration
Applies futuristic cyber-clay glassmorphism, animated SVG holographic branding,
micro-interactions using individual transform properties, and Windows tray assets.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 1. Update ui/dashboard/dashboard.html
dash_html_path = ROOT / "ui" / "dashboard" / "dashboard.html"
dash_html = dash_html_path.read_text(encoding="utf-8")

# Add favicon if not present
if "astra.ico" not in dash_html:
    dash_html = dash_html.replace(
        '<title>Astra Desktop Assistant</title>',
        '<title>Astra Desktop Assistant</title>\n'
        '  <link rel="icon" type="image/x-icon" href="../assets/astra.ico">\n'
        '  <link rel="icon" type="image/svg+xml" href="../assets/logo.svg">'
    )

# Replace plain unicode star brand logo with animated vector SVG
svg_logo_markup = """<div class="brand-logo" title="Astra & Jarvis Core">
          <svg class="brand-logo-svg" viewBox="0 0 100 100" width="28" height="28" aria-hidden="true">
            <defs>
              <linearGradient id="logo-cyan" x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stop-color="#00f5ff" />
                <stop offset="100%" stop-color="#3b82f6" />
              </linearGradient>
              <linearGradient id="logo-purple" x1="0%" y1="100%" x2="100%" y2="0%">
                <stop offset="0%" stop-color="#7928ca" />
                <stop offset="100%" stop-color="#c084fc" />
              </linearGradient>
              <radialGradient id="logo-gold" cx="50%" cy="50%" r="50%">
                <stop offset="0%" stop-color="#ffffff" />
                <stop offset="40%" stop-color="#f59e0b" />
                <stop offset="100%" stop-color="#b45309" />
              </radialGradient>
            </defs>
            <circle class="logo-ring-outer" cx="50" cy="50" r="42" fill="none" stroke="url(#logo-cyan)" stroke-width="3" stroke-dasharray="14 10 26 8" stroke-linecap="round" />
            <circle class="logo-ring-inner" cx="50" cy="50" r="32" fill="none" stroke="url(#logo-purple)" stroke-width="2" stroke-dasharray="8 16 12 10" stroke-linecap="round" />
            <path class="logo-star" d="M 50 16 C 50 34 38 46 20 50 C 38 54 50 66 50 84 C 50 66 62 54 80 50 C 62 46 50 34 50 16 Z" fill="url(#logo-cyan)" />
            <path class="logo-star-cross" d="M 50 30 C 50 42 42 47 34 50 C 42 53 50 58 50 70 C 50 58 58 53 66 50 C 58 47 50 42 50 30 Z" fill="url(#logo-purple)" opacity="0.8" />
            <circle class="logo-reactor-core" cx="50" cy="50" r="10" fill="url(#logo-gold)" />
            <circle cx="50" cy="50" r="4" fill="#ffffff" />
          </svg>
        </div>
        <div class="brand-text-container">
          <span class="brand-text">Astra Assistant</span>
          <span class="brand-subtext">Jarvis AI Edition</span>
        </div>
        <span class="brand-version">v1.1.0</span>"""

dash_html = re.sub(
    r'<div class="brand-logo">✦</div>\s*<span class="brand-text">Astra Assistant</span>\s*<span class="brand-version">v1\.0\.0</span>',
    svg_logo_markup,
    dash_html
)

# Add audio visualizer in titlebar status if not present
if "titlebar-audio-wave" not in dash_html:
    dash_html = dash_html.replace(
        '<div class="titlebar-status no-drag">',
        '<div class="titlebar-status no-drag">\n'
        '        <div class="titlebar-audio-wave" id="titlebar-audio-wave" title="Активность микрофона и звукового ядра Jarvis">\n'
        '          <span class="wave-bar bar-1"></span>\n'
        '          <span class="wave-bar bar-2"></span>\n'
        '          <span class="wave-bar bar-3"></span>\n'
        '          <span class="wave-bar bar-4"></span>\n'
        '          <span class="wave-bar bar-5"></span>\n'
        '        </div>'
    )

dash_html_path.write_text(dash_html, encoding="utf-8")
print("Updated dashboard.html with holographic logo and audio visualizer")

# 2. Update ui/avatar/avatar.html with favicon and logo
av_html_path = ROOT / "ui" / "avatar" / "avatar.html"
if av_html_path.exists():
    av_html = av_html_path.read_text(encoding="utf-8")
    if "astra.ico" not in av_html:
        av_html = av_html.replace(
            '<title>Astra Desktop Assistant — 3D Avatar Overlay</title>',
            '<title>Astra Desktop Assistant — 3D Avatar Overlay</title>\n'
            '  <link rel="icon" type="image/x-icon" href="../assets/astra.ico">\n'
            '  <link rel="icon" type="image/svg+xml" href="../assets/logo.svg">'
        )
        av_html_path.write_text(av_html, encoding="utf-8")
        print("Updated avatar.html with favicon")

# 3. Update ui/dashboard/flow_editor.html with favicon
fe_html_path = ROOT / "ui" / "dashboard" / "flow_editor.html"
if fe_html_path.exists():
    fe_html = fe_html_path.read_text(encoding="utf-8")
    if "astra.ico" not in fe_html:
        fe_html = fe_html.replace(
            '<title>',
            '<link rel="icon" type="image/x-icon" href="../assets/astra.ico">\n'
            '  <link rel="icon" type="image/svg+xml" href="../assets/logo.svg">\n  <title>'
        )
        fe_html_path.write_text(fe_html, encoding="utf-8")
        print("Updated flow_editor.html with favicon")

# 4. Enhance style.css with modern cyber-clay, animations and individual-transform-properties
style_css_path = ROOT / "ui" / "dashboard" / "style.css"
style_css = style_css_path.read_text(encoding="utf-8")

modern_animations_block = """
/* ==========================================================================
   Modernized Design Enhancements & Animations (Astra + Jarvis HUD)
   Adheres to Modern Web Guidance: individual-transform-properties
   ========================================================================== */

/* Brand & Holographic Animated Logo */
.brand-text-container {
  display: flex;
  flex-direction: column;
  line-height: 1.1;
}

.brand-subtext {
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--accent-cyan);
  opacity: 0.85;
}

.brand-logo {
  position: relative;
  width: 32px;
  height: 32px;
  border-radius: 10px;
  background: radial-gradient(circle at 50% 50%, rgba(92, 184, 232, 0.22), rgba(18, 20, 24, 0.95));
  border: 1px solid rgba(92, 184, 232, 0.45);
  box-shadow: 0 0 15px rgba(92, 184, 232, 0.3), inset 0 1px 0 rgba(255, 255, 255, 0.2);
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: visible;
  translate: 0 0;
  scale: 1;
  rotate: 0deg;
  transition: translate 0.25s ease, scale 0.25s ease, box-shadow 0.25s ease;
}

.brand-logo:hover {
  translate: 0 -1px;
  scale: 1.08;
  box-shadow: 0 0 25px rgba(0, 245, 255, 0.5), inset 0 1px 0 rgba(255, 255, 255, 0.4);
}

.brand-logo-svg {
  width: 26px;
  height: 26px;
  overflow: visible;
}

.logo-ring-outer {
  transform-origin: 50px 50px;
  animation: astra-logo-spin 14s linear infinite;
}

.logo-ring-inner {
  transform-origin: 50px 50px;
  animation: astra-logo-spin-rev 9s linear infinite;
}

.logo-star {
  transform-origin: 50px 50px;
  animation: astra-star-pulse 3s ease-in-out infinite alternate;
}

.logo-star-cross {
  transform-origin: 50px 50px;
  animation: astra-star-pulse 2.2s ease-in-out infinite alternate;
}

.logo-reactor-core {
  transform-origin: 50px 50px;
  animation: astra-reactor-glow 2s ease-in-out infinite alternate;
}

@keyframes astra-logo-spin {
  0% { transform: rotate(0deg); }
  100% { transform: rotate(360deg); }
}

@keyframes astra-logo-spin-rev {
  0% { transform: rotate(360deg); }
  100% { transform: rotate(0deg); }
}

@keyframes astra-star-pulse {
  0% { transform: scale(0.95); opacity: 0.85; }
  100% { transform: scale(1.06); opacity: 1; filter: drop-shadow(0 0 6px #00f5ff); }
}

@keyframes astra-reactor-glow {
  0% { transform: scale(0.92); filter: drop-shadow(0 0 3px #f59e0b); }
  100% { transform: scale(1.18); filter: drop-shadow(0 0 10px #f59e0b); }
}

/* Audio Visualizer Wave in Titlebar */
.titlebar-audio-wave {
  display: flex;
  align-items: center;
  gap: 3px;
  height: 22px;
  padding: 0 8px;
  border-radius: var(--radius-pill);
  background: rgba(18, 20, 24, 0.7);
  backdrop-filter: blur(8px);
  border: 1px solid rgba(92, 184, 232, 0.2);
  box-shadow: inset 0 1px 3px rgba(0, 0, 0, 0.4);
}

.wave-bar {
  width: 3px;
  height: 4px;
  border-radius: 2px;
  background: linear-gradient(180deg, #00f5ff 0%, #3b82f6 100%);
  animation: astra-wave-bar 1.1s ease-in-out infinite alternate;
  transform-origin: bottom center;
}

.wave-bar.bar-1 { animation-delay: 0.1s; height: 6px; }
.wave-bar.bar-2 { animation-delay: 0.35s; height: 12px; }
.wave-bar.bar-3 { animation-delay: 0.55s; height: 16px; background: linear-gradient(180deg, #f59e0b 0%, #00f5ff 100%); }
.wave-bar.bar-4 { animation-delay: 0.2s; height: 10px; }
.wave-bar.bar-5 { animation-delay: 0.45s; height: 7px; }

@keyframes astra-wave-bar {
  0% { transform: scaleY(0.35); opacity: 0.55; }
  50% { transform: scaleY(1.35); opacity: 1; filter: drop-shadow(0 0 4px #00f5ff); }
  100% { transform: scaleY(0.55); opacity: 0.8; }
}

/* Modern Identity Transforms on Interactive Cards & Buttons */
.clay-card,
.bento-item,
.command-card,
.plugin-card,
.voice-card {
  position: relative;
  overflow: hidden;
  translate: 0 0;
  scale: 1;
  rotate: 0deg;
  transition: translate 0.28s cubic-bezier(0.16, 1, 0.3, 1),
              scale 0.28s cubic-bezier(0.16, 1, 0.3, 1),
              box-shadow 0.28s ease,
              border-color 0.28s ease,
              background 0.28s ease;
}

.clay-card:hover,
.bento-item:hover,
.command-card:hover,
.plugin-card:hover,
.voice-card:hover {
  translate: 0 -4px;
  scale: 1.012;
  box-shadow: 0 16px 36px rgba(0, 0, 0, 0.65), 0 0 24px rgba(92, 184, 232, 0.18), inset 0 1px 0 rgba(255, 255, 255, 0.14);
  border-color: rgba(92, 184, 232, 0.42);
}

/* Subtle Shimmer Light Sweep on Card Hover */
.clay-card::before,
.bento-item::before,
.command-card::before {
  content: '';
  position: absolute;
  top: 0;
  left: -120%;
  width: 60%;
  height: 100%;
  background: linear-gradient(90deg, transparent, rgba(92, 184, 232, 0.08), transparent);
  pointer-events: none;
  transition: left 0.75s ease;
  z-index: 1;
}

.clay-card:hover::before,
.bento-item:hover::before,
.command-card:hover::before {
  left: 140%;
}

/* Clay Button Micro-interactions (Individual Transforms) */
.clay-btn {
  translate: 0 0;
  scale: 1;
  rotate: 0deg;
  transition: translate 0.2s cubic-bezier(0.16, 1, 0.3, 1),
              scale 0.2s cubic-bezier(0.16, 1, 0.3, 1),
              box-shadow 0.2s ease,
              background 0.2s ease,
              border-color 0.2s ease;
}

.clay-btn:hover {
  translate: 0 -2px;
  scale: 1.02;
  box-shadow: var(--shadow-clay-btn), 0 0 16px rgba(92, 184, 232, 0.25);
}

.clay-btn:active {
  translate: 0 1px;
  scale: 0.98;
  box-shadow: var(--shadow-clay-btn-active);
}

/* Status Pill Buttons (Individual Transforms) */
.status-pill-btn {
  translate: 0 0;
  scale: 1;
  rotate: 0deg;
  transition: translate 0.2s ease, scale 0.2s ease, background 0.2s ease, border-color 0.2s ease, color 0.2s ease;
}

.status-pill-btn:hover {
  translate: 0 -1px;
  scale: 1.03;
}

.status-pill-btn.active {
  box-shadow: 0 0 12px rgba(92, 184, 232, 0.2);
}

/* Navigation Tabs (Individual Transforms) */
.nav-tab-btn {
  translate: 0 0;
  scale: 1;
  rotate: 0deg;
  transition: translate 0.2s ease, scale 0.2s ease, color 0.2s ease, background 0.2s ease;
}

.nav-tab-btn:hover {
  translate: 0 -1px;
  scale: 1.02;
}

.nav-tab-btn.active {
  box-shadow: 0 2px 10px rgba(92, 184, 232, 0.25);
}

/* Pulsing Status Dot Glow Animation */
.status-dot-online {
  position: relative;
  box-shadow: 0 0 8px #10b981;
}

.status-dot-online::after {
  content: '';
  position: absolute;
  inset: -3px;
  border-radius: 50%;
  border: 1.5px solid #10b981;
  animation: status-ring-pulse 2.2s infinite cubic-bezier(0.25, 1, 0.5, 1);
  opacity: 0;
}

@keyframes status-ring-pulse {
  0% { transform: scale(0.8); opacity: 0.9; }
  100% { transform: scale(2.4); opacity: 0; }
}

/* Smooth Tab Content Entrance Animation */
.tab-content {
  translate: 0 0;
  scale: 1;
  rotate: 0deg;
}

.tab-content.active {
  animation: astra-tab-enter 0.35s cubic-bezier(0.16, 1, 0.3, 1) forwards;
}

@keyframes astra-tab-enter {
  0% {
    opacity: 0;
    translate: 0 8px;
  }
  100% {
    opacity: 1;
    translate: 0 0;
  }
}

/* Dynamic Ambient Cyber Lighting on Main App Container */
#app-container {
  background: radial-gradient(circle at 50% -10%, rgba(0, 245, 255, 0.08) 0%, transparent 55%),
              radial-gradient(circle at 90% 90%, rgba(192, 132, 252, 0.06) 0%, transparent 45%),
              radial-gradient(circle at 10% 80%, rgba(245, 158, 11, 0.04) 0%, transparent 40%),
              var(--bg-obsidian);
}

/* Titlebar Cyber Accent Line */
.titlebar::after {
  content: '';
  position: absolute;
  bottom: 0;
  left: 0;
  right: 0;
  height: 1px;
  background: linear-gradient(90deg, transparent, rgba(0, 245, 255, 0.4), rgba(192, 132, 252, 0.4), transparent);
  pointer-events: none;
}
"""

if "Modernized Design Enhancements & Animations" not in style_css:
    style_css += "\n" + modern_animations_block
    style_css_path.write_text(style_css, encoding="utf-8")
    print("Appended modern design enhancements and individual transform animations to style.css")
else:
    print("style.css already contains modern animations block")

print("UI Modernization complete!")
