"""mira_camera_fix_patch.py - v50.1: Mira's camera only
opens when the user asks for it.

Why: v50 put an st.camera_input inside Mira's "Attach a
photo, PDF or CSV" expander. A rendered st.camera_input
shows a LIVE camera preview the moment it exists on the
page, so simply opening the attach section put the user
on camera - Lovish found himself staring at his own live
camera feed when all he wanted was to upload a file.
There was no choice offered first.

What changes (src/app.py only, one anchored block inside
the v50 attach expander; chat.py and voice.py are not
touched):
- A checkbox labelled "Take a photo" (key
  "mira_cam_on", default unticked) now sits inside the
  expander, right after the file uploader.
- The st.camera_input (key "mira_cam", label "Or take a
  photo") is rendered ONLY while that box is ticked.
  Unticked, no camera widget exists on the page at all,
  so the camera can never start on its own.

Behaviour preserved exactly:
- The change-detection loop after the expander already
  treats a None camera value as "no new camera photo".
  The patch simply initialises _mira_cam to None and
  only overwrites it from the widget when the box is
  ticked - so hiding the camera can never clear or
  replace an existing attachment.
- The attachment itself lives in
  session_state["mira_attachment"], not in the widget:
  take a photo, then untick the box, and the photo stays
  attached and Mira can still answer questions about it.
  The "Attached: ..." line and the "Remove" button are
  outside the expander and are unchanged, as are the
  file uploader, both reply paths (typed and voice) and
  everything else in the panel.

Run from the project root:
    .venv/bin/python mira_camera_fix_patch.py
Aborts, changing nothing, if the anchor is not found
exactly once or the patch is already applied.
"""
import sys

APP_PATH = "src/app.py"

OLD = r'''            _mira_up = st.file_uploader(
                "Attach a photo, PDF or CSV",
                type=["png", "jpg", "jpeg", "pdf", "csv"],
                key="mira_file", label_visibility="collapsed")
            _mira_cam = st.camera_input(
                "\U0001F4F7 Or take a photo", key="mira_cam")'''

NEW = r'''            _mira_up = st.file_uploader(
                "Attach a photo, PDF or CSV",
                type=["png", "jpg", "jpeg", "pdf", "csv"],
                key="mira_file", label_visibility="collapsed")
            # v50.1: a rendered st.camera_input shows a
            # live camera preview immediately, which put
            # people on camera just for opening this
            # section. The camera now only exists on the
            # page when the user ticks the box below.
            # Unticked, _mira_cam stays None - exactly
            # what the change detection after the
            # expander already treats as "no new camera
            # photo" - so hiding the camera can never
            # clear an existing attachment.
            _mira_cam = None
            if st.checkbox("\U0001F4F7 Take a photo",
                           key="mira_cam_on", value=False):
                _mira_cam = st.camera_input(
                    "\U0001F4F7 Or take a photo",
                    key="mira_cam")'''


def _size(text):
    return len(text.encode("utf-8"))


def main():
    with open(APP_PATH, "r", encoding="utf-8") as f:
        app = f.read()
    before = _size(app)

    if "mira_cam_on" in app:
        print("ABORT - app.py already has the v50.1 "
              "camera fix")
        return 1
    if app.count(OLD) != 1:
        print("ABORT - app.py attach anchor found " +
              str(app.count(OLD)) + " times (need 1)")
        return 1

    app = app.replace(OLD, NEW, 1)

    with open(APP_PATH, "w", encoding="utf-8") as f:
        f.write(app)
    print("PATCHED OK - app.py %d -> %d bytes"
          % (before, _size(app)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
