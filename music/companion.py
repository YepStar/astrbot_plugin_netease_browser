"""Optional integration through the companion's published facade only."""

import sys


class CompanionPort:
    def __init__(self, context=None):
        self.context = context

    def heart(self, user_id):
        getter = getattr(self.context, "get_registered_star", None)
        star = getter("astrbot_plugin_electronic_heart") if callable(getter) else None
        heart = getattr(star, "star_cls", None) if getattr(star, "activated", True) else None
        if heart and callable(getattr(heart, "blocking_reason", None)) and not heart.blocking_reason():
            if heart.origin.rsplit(":", 1)[-1] == str(user_id):
                return heart
        return None

    def api(self):
        # Discover an already loaded provider; never import/start another plugin.
        for name, module in list(sys.modules.items()):
            if name.endswith("astrbot_plugin_private_companion.main"):
                getter = getattr(module, "get_private_companion_api", None)
                return getter() if getter else None
        return None

    def scene(self, user_id):
        heart = self.heart(user_id)
        if heart:
            return heart.get_scene_context(heart.persona)
        api = self.api()
        return api.get_scene_context(user_id) if api else None

    async def report(self, stage, activity_id, user_id, song=None, **metadata):
        heart = self.heart(user_id)
        if heart:
            title = f"听《{song['name']}》" if song else "听歌"
            try:
                await heart.notify_external_activity(
                    heart.persona, source="netease", activity_id=activity_id,
                    stage=stage, kind="music", title=title, shareable=bool(metadata.get("complete")),
                )
            except (OSError, ValueError, RuntimeError):
                pass
            return
        if stage == "ended":
            self.activity(stage, activity_id, user_id)
        else:
            self.activity(stage, activity_id, user_id, song, **metadata)

    def activity(self, stage, activity_id, user_id, song=None, **metadata):
        api = self.api()
        if not api:
            return
        if stage == "ended":
            api.notify_external_activity_ended(activity_id)
            return
        method = getattr(api, "notify_external_activity_" + stage)
        method(
            activity_id,
            user_id=user_id,
            kind="music_listening",
            label="听《" + song["name"] + "》",
            source_plugin="astrbot_plugin_netease_browser",
            ttl_seconds=120,
            metadata={"song_id": song["id"], **metadata},
        )
