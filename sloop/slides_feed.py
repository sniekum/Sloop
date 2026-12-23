"""Compatibility facade re-exporting `sloop.slides` and `sloop.feed`.

Forwards attribute writes/monkeypatches on `sloop.slides_feed` to the underlying module (`sloop.slides` or
`sloop.feed`) so legacy tests using `patch.object(slides_feed, ...)` continue to work seamlessly.
"""
from __future__ import annotations

import sys
import types

from . import config as cfg  # noqa: F401
from . import feed as _feed
from . import slides as _slides
from .feed import *  # noqa: F401, F403
from .feed import _checkpoint_headline, _classify_q_heading, _cp_list_cache, _feed_cache, _split_option_head  # noqa: F401
from .slides import *  # noqa: F401, F403
from .slides import (  # noqa: F401
    _clip_text,
    _evidence_sig,
    _export_check_yourself_slides,
    _export_start_here_slide,
    _export_terms_slides,
    _extract_slides_note,
    _format_cold_read_for_review,
    _slides_json_block,
    _slides_review_passes,
    _slides_review_rules,
)


class _SlidesFeedFacade(types.ModuleType):
    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        if name in _slides.__dict__:
            setattr(_slides, name, value)
        if name in _feed.__dict__:
            setattr(_feed, name, value)

    def __delattr__(self, name):
        super().__delattr__(name)
        if name in _slides.__dict__:
            delattr(_slides, name)
        if name in _feed.__dict__:
            delattr(_feed, name)


sys.modules[__name__].__class__ = _SlidesFeedFacade
