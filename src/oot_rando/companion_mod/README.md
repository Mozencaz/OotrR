# ImpShot Companion (`impshot/companion`)

Headless **Longshot 4.x** (`api = "0.1"`, `runtime = "js"`) TypeScript/TSX companion mod for **ImpShot-Launcher** and **OotrR / Midna's Devotion**.

## Features
- **Headless Item-Icon HUD Toast Overlay (`ui.hud`)**: Renders non-blocking, positioned item-pickup and Archipelago notification cards (`<Icon item="..." />` directly from the player's RomFS) with configurable screen corner/edge placement (`toast_placement`), duration (`toast_duration`), and enable toggle (`toasts_enabled`). Tracker windows, full check lists, and overlays live in ImpShot's own Qt overlay outside the game process.
- **Universal Pickup & Flag Detection (`items.read`, `actors.read`, `state.read`)**: Combines `items.granted` hooks, active-map + round-robin `RandoCheck.<seed16>.<gid>` chest flag polling, `Rando.Check.<hex>` / `Rando.Seen.<hex>` / `IsGet.*` / `DungeonInfo` delta polling, bottle-family deduplication, and physical floor-contact watchers for unpickable missing-bag ammo drops.
- **Slot-Bound Crash-Safe Archipelago Bridge (`items.grant`, `storage`)**: Coordinates with ImpShot's Python `ArchipelagoClient` (`ws://` & `wss://`) over stock Longshot 4.x `HOS_CONTROL` (`option_set` `impshot_bridge_seq` + `src/bridge_state.json`, which sits in `src/` while `entry = "app/main.tsx"` so `mod_watch_hash` never triggers script reloads) and streams `[IMPSHOT_EVENT]` JSON lines over `HOS_CONTROL` `subscribe(events:["log"])`. Respects Spec 12.5 taint rules with zero `net:*` or unsafe permissions.
