# -*- coding: utf-8 -*-
import base64
import logging
import os
import shutil
import subprocess
import tempfile

from odoo import fields, models

_logger = logging.getLogger(__name__)

# Light VP8: the wall player has no H.264 decoder and decodes in software while it drives the wall.
_WEBM = ["-c:v", "libvpx", "-b:v", "900k", "-crf", "10", "-qmin", "4", "-qmax", "40", "-cpu-used", "2",
         "-vf", "scale=540:-2", "-an", "-f", "webm"]


class XbVaAvatar(models.Model):
    _inherit = "xb.va.avatar"

    xb_wall_video_idle = fields.Binary("Wall video: listening", attachment=True, readonly=True,
                                       help="WebM copy of the listening video, for wall players without MP4. "
                                            "Made by itself when the video changes.")
    xb_wall_video_talk = fields.Binary("Wall video: talking", attachment=True, readonly=True,
                                       help="WebM copy of the talking video, for wall players without MP4. "
                                            "Made by itself when the video changes.")

    def write(self, vals):
        res = super().write(vals)
        kinds = [k for k in ("idle", "talk") if "video_%s" % k in vals]
        if kinds:
            self._xb_wall_make_webm(kinds)
        return res

    def _xb_wall_make_webm(self, kinds=("idle", "talk")):
        """WebM copies of the videos for the wall. Without ffmpeg the wall gets the MP4 alone."""
        ffmpeg = shutil.which("ffmpeg")
        for avatar in self:
            for kind in kinds:
                mp4 = avatar["video_%s" % kind]
                webm = False
                if mp4 and ffmpeg:
                    with tempfile.TemporaryDirectory() as tmp:
                        src, dst = os.path.join(tmp, "in.mp4"), os.path.join(tmp, "out.webm")
                        with open(src, "wb") as f:
                            f.write(base64.b64decode(mp4))
                        try:
                            subprocess.run([ffmpeg, "-v", "error", "-y", "-i", src] + _WEBM + [dst],
                                           check=True, timeout=300, capture_output=True)
                            with open(dst, "rb") as f:
                                webm = base64.b64encode(f.read())
                        except (subprocess.SubprocessError, OSError) as e:
                            _logger.warning("Wall WebM for avatar %s (%s) failed: %s", avatar.id, kind, e)
                super(XbVaAvatar, avatar).write({"xb_wall_video_%s" % kind: webm})
