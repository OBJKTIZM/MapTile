"""Run the macOS folder picker on the local desktop."""

import json
from pathlib import Path
from subprocess import run


FOLDER_PICKER = """
ObjC.import("AppKit");

function run([message, prompt, directory]) {
  const app = $.NSApplication.sharedApplication;
  app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
  const panel = $.NSOpenPanel.openPanel;
  panel.title = "MapTile";
  panel.message = message;
  panel.prompt = prompt;
  panel.canChooseFiles = false;
  panel.canChooseDirectories = true;
  panel.allowsMultipleSelection = false;
  panel.canCreateDirectories = prompt === "Choose Location";
  panel.directoryURL = $.NSURL.fileURLWithPath(directory);
  app.activateIgnoringOtherApps(true);
  const accepted = Number(panel.runModal) === Number($.NSModalResponseOK);
  return JSON.stringify(accepted ? ObjC.unwrap(panel.URL.path) : null);
}
"""


def pick_folder(message, prompt, directory):
    try:
        result = run(["/usr/bin/osascript", "-l", "JavaScript", "-e", FOLDER_PICKER,
                      message, prompt, str(directory)], capture_output=True, text=True)
    except FileNotFoundError as error:
        raise RuntimeError("The folder picker requires MapTile to run on a Mac.") from error
    if result.returncode:
        print(result.stderr.strip(), flush=True)
        raise RuntimeError("MapTile could not display the macOS folder picker.")
    path = json.loads(result.stdout)
    return Path(path) if path else None


def show_in_finder(folder):
    if not folder.is_dir():
        raise ValueError("The project folder is no longer available.")
    try:
        result = run(["/usr/bin/open", "-a", "Finder", str(folder)], capture_output=True, text=True)
    except FileNotFoundError as error:
        raise RuntimeError("Finder is available when MapTile runs on a Mac.") from error
    if result.returncode:
        print(result.stderr.strip(), flush=True)
        raise RuntimeError("MapTile could not open the project folder in Finder.")
