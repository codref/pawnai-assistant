// XDG autostart entry (~/.config/autostart/pawn-desktop.desktop).
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

function entryPath(home = os.homedir()) {
  const base = process.env.XDG_CONFIG_HOME || path.join(home, ".config");
  return path.join(base, "autostart", "pawn-desktop.desktop");
}

function desktopEntry(execLine) {
  return [
    "[Desktop Entry]",
    "Type=Application",
    "Name=PAWN",
    "Comment=PAWN voice assistant and recorder",
    `Exec=${execLine} --minimized`,
    "Icon=pawn-desktop",
    "Terminal=false",
    "X-GNOME-Autostart-enabled=true",
    "",
  ].join("\n");
}

function set(enabled, execLine, file = entryPath()) {
  if (enabled) {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, desktopEntry(execLine));
  } else if (fs.existsSync(file)) {
    fs.unlinkSync(file);
  }
}

module.exports = { entryPath, desktopEntry, set };
