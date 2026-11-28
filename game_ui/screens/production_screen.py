from ..renderer import RESOURCE_NAMES, duration_label, resource_name, unit_label


class ProductionScreen:
    scale_to_window = True
    design_size = (912, 438)

    VISIBLE_RECIPES = 5

    RESOURCE_NAMES = RESOURCE_NAMES

    def __init__(self, service, inventory_id=None):
        self.service = service
        self.inventory_id = (
            service.player_inventory_id if inventory_id is None else inventory_id
        )
        self.selected_index = 0
        self.selected_facility_id = None
        self.message = ""

    def set_facility(self, facility_id):
        if not isinstance(facility_id, str) or not facility_id.strip():
            raise ValueError("facility_id must be a non-empty string.")
        self.selected_facility_id = facility_id
        self.selected_index = 0

    @staticmethod
    def _resource_id(resource):
        return getattr(resource, "value", str(resource))

    @classmethod
    def _resource_name(cls, resource):
        return resource_name(resource)

    @staticmethod
    def _recipe_title(recipe):
        title = getattr(recipe, "name", None) or recipe.recipe_id
        return str(title).replace("_", " ").capitalize()

    def _get_recipes(self):
        return self.service.recipes_state()

    def _get_facility(self, recipe):
        return self.service.production_facility_for_recipe(
            recipe.recipe_id,
            self.selected_facility_id,
        )

    # Real job states: planned -> running -> completed/cancelled/failed.
    # "planned" counts as active, otherwise a freshly started job (still
    # planned until the first tick) would let the recipe be started twice.
    ACTIVE_JOB_STATES = ("planned", "running")

    _frame_snapshot = None

    def _snapshot(self):
        """State snapshot built once per frame, not once per recipe row."""
        if self._frame_snapshot is not None:
            return self._frame_snapshot
        return self.service.state()

    def _active_jobs(self, recipe):
        return [
            job
            for job in self._snapshot().jobs
            if job.recipe_id == recipe.recipe_id
            and job.inventory_id == self.inventory_id
            and job.state in self.ACTIVE_JOB_STATES
        ]

    def _job_progress(self, job):
        """Return (elapsed_ticks, total_ticks) of a job."""
        total = max(1, job.end_tick - job.start_tick)
        elapsed = max(0, min(total, self._snapshot().simulation_tick - job.start_tick))
        return elapsed, total

    def _inventory_stocks(self):
        inventory = self.service.inventory(self.inventory_id)
        return {
            resource: (amount, unit)
            for resource, amount, unit in inventory.stocks
        }

    def _missing_inputs(self, recipe):
        stocks = self._inventory_stocks()
        item_stacks = dict(self.service.inventory(self.inventory_id).items)
        missing = []

        for resource, quantity in recipe.inputs:
            resource_id = self._resource_id(resource)
            amount = stocks.get(resource_id, (0, quantity.unit.value))[0]

            if amount < quantity.value:
                missing.append(
                    f"{self._resource_name(resource)} "
                    f"(gerekli: {quantity.value}, mevcut: {amount})"
                )

        for item_id, quantity in recipe.item_inputs:
            available = item_stacks.get(item_id, 0)
            if available < quantity:
                missing.append(f"{item_id.replace('_', ' ')} (gerekli: {quantity}, mevcut: {available})")

        return missing

    def _can_start(self, recipe):
        if self._active_jobs(recipe):
            return False, "Bu tarif için üretim zaten devam ediyor."

        missing = self._missing_inputs(recipe)
        if missing:
            return False, "Eksik malzeme/kaynak: " + ", ".join(missing)

        if self._get_facility(recipe) is None:
            return False, "Uygun ve boş bir tesis bulunamadı."

        return True, ""

    def _start_production(self, recipe):
        can_start, reason = self._can_start(recipe)

        if not can_start:
            self.message = reason
            return

        facility = self._get_facility(recipe)

        try:
            self.service.start_production(
                recipe.recipe_id,
                self.inventory_id,
                facility.facility_id,
            )
            self.message = (
                f"{self._recipe_title(recipe)} üretimi başlatıldı. "
                "Space ile zamanı ilerlet."
            )
        except (KeyError, ValueError, RuntimeError) as error:
            self.message = f"Üretim başarısız: {error}"

    def handle(self, state):
        self._frame_snapshot = None

        # Üretim ve toplama faaliyetleri aynı canonical simulation tick'iyle ilerler.
        if state.pressed("wait"):
            try:
                self.service.advance_by(1)
                self.message = "Zaman ilerletildi."
            except (ValueError, RuntimeError) as error:
                self.message = f"Zaman ilerletilemedi: {error}"

        recipes = self._get_recipes()

        if not recipes:
            self.message = "Kullanılabilir tarif bulunamadı."
            return None

        self.selected_index = max(
            0,
            min(self.selected_index, len(recipes) - 1),
        )

        if state.pressed("up"):
            self.selected_index = (
                self.selected_index - 1
            ) % len(recipes)
            self.message = ""

        if state.pressed("down"):
            self.selected_index = (
                self.selected_index + 1
            ) % len(recipes)
            self.message = ""

        # Fareyle tarif satiri secimi.
        if state.mouse_clicked and state.mouse_pos is not None:
            mouse_x, mouse_y = state.mouse_pos

            list_x_min, list_x_max = 48, 316
            list_y_min = 190
            row_height = 38

            first_visible = max(
                0,
                min(
                    self.selected_index,
                    len(recipes) - self.VISIBLE_RECIPES,
                ),
            )

            if (
                list_x_min <= mouse_x <= list_x_max
                and list_y_min <= mouse_y
                < list_y_min + self.VISIBLE_RECIPES * row_height
            ):
                row = (mouse_y - list_y_min) // row_height
                clicked_index = first_visible + row

                if clicked_index < len(recipes):
                    self.selected_index = clicked_index
                    self.message = ""

            # Fareyle uretimi baslat.
            if 620 <= mouse_x <= 900 and 430 <= mouse_y <= 472:
                self._start_production(recipes[self.selected_index])

        # Klavyeyle uretimi baslat.
        if state.pressed("confirm"):
            self._start_production(recipes[self.selected_index])

        return None

    def render(self, renderer):
        """Draw production content inside the managed window viewport."""
        self._frame_snapshot = self.service.state()
        recipes = self._get_recipes()

        # WindowManager owns the outer frame, title bar, and close control.
        # Keep every production element inside its 912x438 content viewport.
        renderer.panel(renderer.pg.Rect(36, 136, 292, 402))
        renderer.panel(renderer.pg.Rect(340, 136, 584, 402))
        renderer.text("Tarifler", 56, 154, title=True)

        if not recipes:
            renderer.text(
                "Tarif bulunamadı.",
                60, 205, (230, 130, 120),
            )
            return

        self.selected_index = max(
            0,
            min(self.selected_index, len(recipes) - 1),
        )

        first_visible = max(
            0,
            min(
                self.selected_index,
                len(recipes) - self.VISIBLE_RECIPES,
            ),
        )
        visible_recipes = recipes[
            first_visible:first_visible + self.VISIBLE_RECIPES
        ]

        for row, recipe in enumerate(visible_recipes):
            index = first_visible + row
            selected = index == self.selected_index
            rect = renderer.pg.Rect(48, 190 + row * 38, 268, 34)
            renderer.panel(
                rect,
                (55, 75, 105) if selected else (38, 49, 69),
                (245, 210, 120) if selected else (62, 78, 101),
            )
            startable, _why = self._can_start(recipe)
            busy = bool(self._active_jobs(recipe))
            dot = (
                (110, 170, 230) if busy
                else (140, 220, 160) if startable
                else (230, 130, 120)
            )
            renderer.pg.draw.circle(
                renderer.surface, dot, (rect.x + 14, rect.centery), 6,
            )
            renderer.text(
                renderer.fit_text(self._recipe_title(recipe), rect.width - 40),
                rect.x + 28, rect.y + 8,
                (245, 220, 155) if selected else (220, 225, 235),
            )

        if len(recipes) > self.VISIBLE_RECIPES:
            renderer.text(
                f"{self.selected_index + 1}/{len(recipes)} tarif",
                58, 390, (155, 172, 196),
            )

        recipe = recipes[self.selected_index]
        renderer.text(
            renderer.fit_text(self._recipe_title(recipe), 520, title=True),
            364, 154,
            title=True,
        )
        renderer.text("Girdiler", 364, 205, (170, 195, 230))

        stocks = self._inventory_stocks()
        y = 235
        for resource, quantity in recipe.inputs:
            resource_id = self._resource_id(resource)
            available = stocks.get(
                resource_id, (0, quantity.unit.value)
            )[0]
            enough = available >= quantity.value
            renderer.resource_icon(367, y + 2, resource)
            renderer.text(
                f"{self._resource_name(resource)}: "
                f"{quantity.value} {unit_label(quantity.unit)} "
                f"(envanter: {available})",
                391, y,
                (140, 220, 160) if enough else (230, 130, 120),
            )
            y += 28

        for item_id, quantity in recipe.item_inputs:
            available = dict(self.service.inventory(self.inventory_id).items).get(item_id, 0)
            enough = available >= quantity
            renderer.text(
                f"{item_id.replace('_', ' ')}: {quantity} (envanter: {available})",
                391, y, (140, 220, 160) if enough else (230, 130, 120),
            )
            y += 28

        renderer.text("Çıktılar", 364, y + 5, (170, 195, 230))
        y += 35
        for resource, quantity in recipe.outputs:
            renderer.resource_icon(367, y + 2, resource)
            renderer.text(
                f"{self._resource_name(resource)}: "
                f"{quantity.value} {unit_label(quantity.unit)}",
                391, y,
            )
            y += 28

        for item_id, quantity in recipe.item_outputs:
            renderer.text(f"{item_id.replace('_', ' ')}: {quantity}", 391, y)
            y += 28

        renderer.text(
            f"Süre: {duration_label(recipe.processing_time.value)}",
            364, min(y + 5, 385),
        )
        facility = self._get_facility(recipe)
        facility_text = (
            f"Tesis: {facility.facility_id}"
            if facility is not None
            else "Uygun ve boş tesis yok"
        )
        renderer.text(
            facility_text,
            364, 395,
            (140, 220, 160) if facility else (230, 130, 120),
        )

        can_start, reason = self._can_start(recipe)
        running = self._active_jobs(recipe)
        if running:
            elapsed, total = self._job_progress(running[0])
            renderer.text(
                f"Üretiliyor: {duration_label(elapsed)} / "
                f"{duration_label(total)}",
                364, 421, (130, 180, 235),
            )
            renderer.bar(
                renderer.pg.Rect(364, 443, 200, 14),
                elapsed / total,
                (110, 170, 230),
            )

        renderer.action_button(
            renderer.pg.Rect(620, 430, 280, 42),
            "ENTER",
            "Üretimi başlat",
            enabled=can_start,
            selected=True,
        )

        if self.message:
            renderer.text(
                renderer.fit_text(self.message, 520),
                364, 490,
                (230, 190, 110),
            )
        elif not can_start:
            renderer.text(
                renderer.fit_text(reason, 520),
                364, 490,
                (230, 130, 120),
            )
