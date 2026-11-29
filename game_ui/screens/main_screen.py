"""Persistent gameplay surface backed by the authoritative axial world."""

from game_ui.world_rendering.hex_gameplay_view import HexGameplayView
from core.domain.movement import MovementIntent
from core.domain.physics import Vector2


class MainScreen:
    """Render the live HexWorldRuntime when the active package provides one."""

    def __init__(self, service):
        self.service = service
        self.message = "Yeni dünya haritası hazırlanıyor."
        self._hex_view = None
        self.selected_npc_id = None
        self.selected_scene_object_id = None
        self.context_menu_npc_id = None
        self.context_menu_position = None
        self.context_menu_is_companion = False
        self.context_menu_target_id = None
        self.context_menu_target_kind = None
        self.selected_interaction_target_id = None
        self.notice = None

    def _runtime(self):
        return getattr(self.service, "hex_world_runtime", None)

    def _view(self):
        if self._hex_view is None:
            self._hex_view = HexGameplayView(self.service)
        return self._hex_view

    def movement_intent_to_world(self, intent: MovementIntent) -> MovementIntent:
        """Convert screen-relative keyboard input into canonical world space."""
        if not isinstance(intent, MovementIntent):
            raise TypeError("intent must be a MovementIntent")
        world_x, world_y = self._view().transform.unproject_vector(
            intent.direction.x, intent.direction.y,
        )
        return MovementIntent(Vector2(world_x, world_y), intent.mode)

    def update(self, elapsed_seconds=0.0):
        if self._runtime() is not None:
            self._view().update(elapsed_seconds)

    def cancel_click_to_move(self):
        """Give direct keyboard movement priority over an active click destination."""
        if self._hex_view is not None:
            self._hex_view._clear_move_goal()

    @property
    def has_click_move_goal(self):
        return self._hex_view is not None and self._hex_view.has_click_move_goal

    def click_move_intent(self):
        if self._hex_view is None:
            from core.domain.movement import MovementIntent
            return MovementIntent()
        return self._hex_view.click_move_intent()

    def click_move_target(self):
        if self._hex_view is None:
            return None
        return self._hex_view.click_move_target()

    def handle(self, state):
        if self._runtime() is not None:
            result = self._view().handle(state)
            self.selected_scene_object_id = getattr(
                self._view(), "selected_scene_object_id", None,
            )
            self.context_menu_npc_id = getattr(
                self._view(), "context_menu_npc_id", None,
            )
            self.context_menu_position = getattr(
                self._view(), "context_menu_position", None,
            )
            self.context_menu_is_companion = getattr(
                self._view(), "context_menu_is_companion", False,
            )
            self.context_menu_target_id = getattr(
                self._view(), "context_menu_target_id", None,
            )
            self.context_menu_target_kind = getattr(
                self._view(), "context_menu_target_kind", None,
            )
            self.selected_interaction_target_id = getattr(
                self._view(), "selected_interaction_target_id", None,
            )
            if result == "floor_placed":
                self.notice = "Ahşap zemin yerleştirildi."
                return None
            if result == "floor_placement_failed":
                self.notice = getattr(self._view(), "placement_message", "Zemin yerleştirilemedi.")
                return None
            if result == "structure_placed":
                self.notice = "Ahşap duvar yerleştirildi."
                return None
            if result == "structure_placement_failed":
                self.notice = getattr(self._view(), "placement_message", "Yapı parçası yerleştirilemedi.")
                return None
            if result == "dialogue":
                self.selected_npc_id = self._view().selected_npc_id
                self.selected_scene_object_id = None
                return "dialogue"
            if result == "inspect":
                self.selected_scene_object_id = self._view().selected_scene_object_id
                self.context_menu_npc_id = None
                return "inspect"
            if result == "companion_menu":
                return "companion_menu"
            if result == "npc_menu":
                return "npc_menu"
            if result == "inspect_npc":
                self.notice = f"NPC: {getattr(self._view(), 'selected_npc_id', 'Bilinmeyen')}"
                return "inspect_npc"
            if result == "companion_command":
                self.context_menu_npc_id = None
                self.context_menu_position = None
                self.notice = "Yoldaş komutu uygulandı."
                return "companion_command"
            if result == "tree_fell":
                try:
                    self.service.start_tree_felling(
                        self.service.player_actor_id,
                        self.selected_interaction_target_id,
                        self.service.player_inventory_id,
                    )
                    self.notice = "Ağaç kesiliyor."
                except (KeyError, ValueError, RuntimeError) as error:
                    self.notice = str(error)
                return "tree_felling_started"
            if result in {"world_target_menu", "gather", "inspect_target"}:
                if result == "inspect_target":
                    self.notice = (
                        f"Hedef: {self.selected_interaction_target_id}"
                    )
                return result
            if isinstance(result, str) and (
                result.startswith("container:") or result.startswith("door:") or result.startswith("structure:")
            ):
                return result
        return None

    def begin_wooden_floor_placement(self):
        self._view().begin_wooden_floor_placement()
        self.notice = "Ahşap zemin: uygun altıgen hücreye sol tıkla. İptal: sağ tık / Esc."

    def begin_structure_placement(self, part_definition_id: str):
        self._view().begin_structure_placement(part_definition_id)
        self.notice = "Ahşap duvar: uygun altıgen hücreye sol tıkla. İptal: sağ tık / Esc."

    def render(self, renderer):
        if self._runtime() is not None and self._view().render(renderer):
            # The hex gameplay view owns the world scene; MainScreen owns the
            # persistent player-facing chrome drawn above and below that scene.
            renderer.hud(self.service)
            renderer.resource_bar(self.service)
            if self.selected_scene_object_id is not None:
                renderer.text(
                    f"Seçili çevre nesnesi: {self.selected_scene_object_id}",
                    28, 34,
                )
            if self.notice is not None:
                renderer.text(self.notice, 28, 58)
            activities_state = getattr(self.service, "activities_state", None)
            activities = activities_state() if callable(activities_state) else ()
            active_tree_activity = next(
                (
                    activity for activity in activities
                    if activity.actor_id == self.service.player_actor_id
                    and activity.activity_type == "tree_felling"
                    and activity.state == "running"
                ),
                None,
            )
            if active_tree_activity is not None:
                bar_x, bar_y, bar_width, bar_height = 28, 86, 240, 12
                renderer.pg.draw.rect(
                    renderer.surface, (34, 39, 34),
                    renderer.pg.Rect(bar_x, bar_y, bar_width, bar_height),
                )
                renderer.pg.draw.rect(
                    renderer.surface, (177, 139, 75),
                    renderer.pg.Rect(
                        bar_x, bar_y,
                        max(0, round(bar_width * active_tree_activity.progress)),
                        bar_height,
                    ),
                )
                renderer.text(
                    f"Ağaç kesiliyor: %{round(active_tree_activity.progress * 100)}",
                    bar_x, bar_y + 16,
                )
            if self.context_menu_position is not None and (
                self.context_menu_npc_id is not None
                or self.context_menu_target_kind is not None
            ):
                x, y = self.context_menu_position
                x = min(max(8, x), max(8, renderer.width - 184))
                y = min(max(8, y), max(8, renderer.height - 64))
                menu = renderer.pg.Rect(x, y, 176, 56)
                renderer.panel(menu, (28, 35, 49), (131, 151, 176))
                if self.context_menu_is_companion:
                    renderer.text("Beni takip et", x + 10, y + 6)
                    renderer.text("Burada bekle", x + 10, y + 31)
                elif self.context_menu_npc_id is not None:
                    renderer.text("Konuş", x + 10, y + 6)
                    renderer.text("İncele", x + 10, y + 31)
                else:
                    first_label = {
                        "resource_node": "Topla",
                        "tree": "Ağacı kes",
                        "container": "Aç",
                        "door": "Kullan",
                        "structure": "Kullan",
                    }.get(self.context_menu_target_kind, "Kullan")
                    renderer.text(first_label, x + 10, y + 6)
                    renderer.text("İncele", x + 10, y + 31)
            return

        panel = renderer.pg.Rect(
            24, 124, max(1, renderer.width - 48), max(1, renderer.height - 212)
        )
        renderer.panel(panel, (19, 26, 38), (62, 78, 101))
        renderer.text("ELDORIA", 48, 140)
        renderer.text(self.message, 48, 196)
        renderer.text(
            "Eski kare harita sistemi devreden çıkarıldı. Yeni axial dünya "
            "verileri ve oyuncu başlangıç hücresi hazır olduğunda oyun alanı açılacak.",
            48, 236,
        )
