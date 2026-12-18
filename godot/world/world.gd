extends RefCounted
## The world's rules (M45). The same rules as src/aether/world/rules.py, which is the reference: a change
## goes into both, and scripts/world_smoke.py runs the same visit against either.
##
## x is east, z is south (north is -z). `now` is real unix time, passed in. What cannot be done is
## answered as {"error": CODE, "message": ...}.

const B := preload("res://body.gd")
const DAY := 86400.0
const COMPASS := ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]
const NEAR_MAX := 12
const OFFER_NEAR := 6
const OFFER_FAR := 4
const FIRST_MADE := 100
const STANDING_ONLY := ["go_to", "throw", "balance", "practise", "camera_place", "camera_take",
	"mirror", "look_choose", "look_set", "look_text"]
const LOOK_ACTIONS := ["mirror", "look_choose", "look_set", "look_text", "look_back"]
## M52: characters a name or pronouns may not have, above U+00BF (see text_allowed)
const TEXT_BARRED := [[0x2000, 0x206F], [0x2190, 0x2BFF], [0x3000, 0x303F], [0xD800, 0xF8FF], [0xFE00, 0xFE0F],
	[0xFEFF, 0xFEFF], [0xFF00, 0xFF0F], [0xFF1A, 0xFF20], [0xFF3B, 0xFF40], [0xFF5B, 0xFF65], [0xFFF0, 0xFFFF], [0x1F000, 0x1FAFF],
	[0xE0000, 0x10FFFF]]
const AHEAD := {
	"north": [0.0, -0.5], "north-east": [0.35, -0.35], "east": [0.5, 0.0], "south-east": [0.35, 0.35],
	"south": [0.0, 0.5], "south-west": [-0.35, 0.35], "west": [-0.5, 0.0], "north-west": [-0.35, -0.35]}
const PHASE_TEXT := {"dawn": "dawn is breaking", "day": "it is full day now", "dusk": "dusk is falling",
	"night": "night has come"}

var d: Dictionary
var epoch: float
var start_world: float
var objects: Dictionary = {}
var body: Dictionary = {}
var places: Dictionary = {}
var out: Array = []
var last_phase = null
var last_spell = null
var last_hour = null
var last_season = null
var made := FIRST_MADE
var grown := 0.0
var skills: Dictionary = {}
var cameras: Dictionary = {}
var cams := 0
## M52: her look; nothing chosen at first. "open": the mirror's list she is in (null, "mirror", a part)
var look: Dictionary = {}
## M51: with a body in the engine's physics, where she is and when she arrives is the physics' to say: the
## server sets body["at"] and calls arrive() and fall(). Off, she walks a straight line.
var physical := false


func _init(definition: Dictionary, now: float, state = null) -> void:
	d = definition
	if state != null:
		epoch = float(state["epoch"])
		start_world = float(state["start_world"])
		objects = state["objects"].duplicate(true)
		body = state["body"].duplicate(true)
		made = int(state["made"])
		grown = float(state["grown"])
		skills = state["skills"].duplicate(true)
		for name in d["skills"]:  # a controller added since (M43 S7: walk)
			if not skills.has(name):
				skills[name] = {"params": B.defaults(d["skills"][name]), "tries": 0, "uses": 0, "best": null}
		cameras = state["cameras"].duplicate(true)
		cams = int(state["cams"])
		look = state["look"].duplicate(true)
		for c in cameras.values():
			c["n"] = int(c["n"])
			c["yaw"] = int(c["yaw"])
		for k in skills.values():
			k["tries"] = int(k["tries"])
			k["uses"] = int(k["uses"])
		for o in objects.values():
			o["capacity"] = int(o["capacity"])
	else:
		epoch = now
		start_world = float(d.get("start_hour", 6)) * 3600.0
		grown = start_world
		for name in d["skills"]:
			skills[name] = {"params": B.defaults(d["skills"][name]), "tries": 0, "uses": 0, "best": null}
		for o in d["objects"]:
			objects[o["id"]] = _thing(o["id"], o["kind"], o, o.get("at"), o.get("in"))
		body = {"at": [float(d["spawn"][0]), float(d["spawn"][1])], "holding": null, "facing": "north",
			"walk": null, "posture": "standing", "seat": null}
		var parts := {}
		for p in d["look"]["parts"]:
			parts[p["id"]] = null
		look = {"parts": parts, "name": null, "pronouns": null, "open": null}
	for p in d["places"]:
		places[p["id"]] = p


static func refuse(code: String, message: String = "") -> Dictionary:
	return {"error": code, "message": message}


static func r2(x: float) -> float:
	return snappedf(x, 0.01)


static func r1(x: float) -> float:
	return snappedf(x, 0.1)


# ---------------------------------------------------------------------- state

static func _thing(oid: String, kind: String, props: Dictionary, at = null, into = null) -> Dictionary:
	var place = null
	if at != null:
		place = [float(at[0]), float(at[1])]
	return {"id": oid, "kind": kind, "name": props["name"], "desc": props.get("desc", ""),
		"portable": bool(props.get("portable", false)), "container": bool(props.get("container", false)),
		"surface": bool(props.get("surface", false)), "capacity": int(props.get("capacity", 0)),
		"vessel": bool(props.get("vessel", false)), "water": false, "plant": null,
		"mass": props.get("mass"), "mark": bool(props.get("mark", false)), "stand": bool(props.get("stand", false)),
		"seat": float(props.get("seat", 0.0)), "mirror": bool(props.get("mirror", false)), "at": place, "in": into,
		"held": false}


## A new thing of a kind from the definition's `kinds`, with the next id.
func _make(kind: String, at = null, into = null) -> Dictionary:
	var oid := "%s-%d" % [kind, made]
	made += 1
	var obj := _thing(oid, kind, d["kinds"][kind], at, into)
	objects[oid] = obj
	return obj


func state() -> Dictionary:
	return {"epoch": epoch, "start_world": start_world, "objects": objects.duplicate(true),
		"body": body.duplicate(true), "made": made, "grown": grown, "skills": skills.duplicate(true),
		"cameras": cameras.duplicate(true), "cams": cams, "look": look.duplicate(true)}


func emit(kind: String, text: String = "", data: Dictionary = {}) -> void:
	out.append({"kind": kind, "text": text, "data": data})


func drain() -> Array:
	var events := out
	out = []
	return events


# ---------------------------------------------------------------------- time and weather

static func phase(hour: float, rise: float = 6.0, sunset: float = 18.0) -> String:
	if hour < rise - 1.0 or hour >= sunset + 2.0:
		return "night"
	if hour < rise + 1.0:
		return "dawn"
	if hour < sunset:
		return "day"
	return "dusk"


static func weather_kind(spell: int, world_seed: int, kinds: Array) -> String:
	var x: int = (spell + world_seed * 7919) & 0xFFFFFFFF
	for i in 2:
		x ^= x >> 16
		x = (x * 0x45D9F3B) & 0xFFFFFFFF
	x ^= x >> 16
	return kinds[x % kinds.size()]


static func sun(hour: float, rise: float = 6.0, sunset: float = 18.0) -> float:
	return sin(PI * (hour - rise) / (sunset - rise))


static func light(hour: float, kind: String, rise: float = 6.0, sunset: float = 18.0) -> float:
	var level := 0.0
	if hour > rise and hour < sunset:
		level = sqrt(maxf(0.0, sun(hour, rise, sunset)))
	level *= float({"cloudy": 0.8, "rain": 0.6, "fog": 0.7, "snow": 0.7}.get(kind, 1.0))
	return r2(maxf(0.05, level))


static func temperature(hour: float, kind: String, offset: float = 0.0) -> int:
	var t := 15.0 + offset + 6.0 * sin(PI * (hour - 9.0) / 12.0)
	t -= float({"rain": 3.0, "windy": 1.0, "fog": 1.0, "snow": 2.0}.get(kind, 0.0))
	return int(floor(t + 0.5))


static func clock_text(world_seconds: float) -> String:
	var s := int(world_seconds) % 86400
	return "%02d:%02d" % [s / 3600, (s / 60) % 60]


static func direction(dx: float, dz: float) -> String:
	if Vector2(dx, dz).length() < 0.5:
		return "here"
	var angle := fposmod(rad_to_deg(atan2(dx, -dz)), 360.0)
	return COMPASS[int((angle + 22.5) / 45.0) % 8]


func world_seconds(now: float) -> float:
	return start_world + maxf(0.0, now - epoch) * float(d["time_scale"])


func hour(now: float) -> float:
	return fmod(world_seconds(now), DAY) / 3600.0


func spell(now: float) -> int:
	return int(floor(world_seconds(now) / (float(d["weather_hours"]) * 3600.0)))


func season_index(ws: float) -> int:
	return int(floor(ws / (float(d["season_days"]) * DAY))) % d["seasons"].size()


func season(now: float) -> Dictionary:
	var ws := world_seconds(now)
	var length := float(d["season_days"]) * DAY
	var s: Dictionary = d["seasons"][season_index(ws)]
	return {"name": s["name"], "day": int(floor(fmod(ws, length) / DAY)) + 1, "days": int(d["season_days"]),
		"year": int(floor(ws / (length * d["seasons"].size()))) + 1}


func _season(now: float) -> Dictionary:
	return d["seasons"][season_index(world_seconds(now))]


## The weather of a spell: a function of the seed, the spell and the season it starts in.
func spell_kind(s: int) -> String:
	var start := s * float(d["weather_hours"]) * 3600.0
	return weather_kind(s, int(d["seed"]), d["seasons"][season_index(start)]["weather"])


func weather(now: float) -> Dictionary:
	var s := spell(now)
	var kind := spell_kind(s)
	return {"kind": kind, "temp_c": temperature(hour(now), kind, float(_season(now)["temp"])),
		"since": clock_text(s * float(d["weather_hours"]) * 3600.0)}


func time(now: float) -> Dictionary:
	var ws := world_seconds(now)
	var h := hour(now)
	var s := _season(now)
	var named := season(now)
	return {"day": int(floor(ws / DAY)) + 1, "clock": clock_text(ws),
		"phase": phase(h, float(s["rise"]), float(s["set"])),
		"light": light(h, weather(now)["kind"], float(s["rise"]), float(s["set"])),
		"season": named["name"], "season_day": named["day"], "season_days": named["days"], "year": named["year"],
		"world_seconds": int(ws), "scale": d["time_scale"]}


func sight(now: float) -> float:
	var kind: String = weather(now)["kind"]
	var far := float(d["sight_night"]) + (float(d["sight_day"]) - float(d["sight_night"])) * float(time(now)["light"])
	if kind == "fog" or kind == "snow":
		far *= 0.5
	return r1(far)


# ---------------------------------------------------------------------- the passing of time

func tick(now: float) -> void:
	_walk(now)
	grow(now)
	var ws := world_seconds(now)
	var h := int(floor(ws / 3600.0))
	var p: String = time(now)["phase"]
	var named := season(now)
	var s := spell(now)
	if last_hour != null and h != last_hour:
		emit("hour", "", {"day": int(floor(ws / DAY)) + 1, "clock": clock_text(ws)})
	if last_phase != null and p != last_phase:
		emit("phase", PHASE_TEXT[p], {"phase": p, "clock": clock_text(ws)})
	if last_spell != null and s != last_spell:
		var w := weather(now)
		emit("weather", "the weather turned: %s" % w["kind"], w)
	if last_season != null and named["name"] != last_season:
		emit("season", "%s has come" % named["name"], {"season": named["name"], "year": named["year"]})
	last_hour = h
	last_phase = p
	last_spell = s
	last_season = named["name"]


# ---------------------------------------------------------------------- growing

func plants() -> Array:
	var ids := objects.keys()
	ids.sort()
	var result := []
	for id in ids:
		if objects[id]["plant"] != null:
			result.append(objects[id])
	return result


func _stage(species: Dictionary, growth: float) -> int:
	var index := 0
	for i in species["stages"].size():
		if growth >= float(species["stages"][i][0]):
			index = i
	return index


## Bring every plant up to now, one weather spell at a time (see rules.py: grow).
func grow(now: float) -> void:
	var ws := world_seconds(now)
	var step := float(d["weather_hours"]) * 3600.0
	var t := grown
	while t < ws:
		var s := int(floor(t / step))
		var end := minf(ws, (s + 1) * step)
		var current: Dictionary = d["seasons"][season_index(t)]
		var rain := spell_kind(s) == "rain"
		var days := (end - t) / DAY
		for o in plants():
			var p: Dictionary = o["plant"]
			var species: Dictionary = d["plants"][p["species"]]
			if rain:
				p["moist_until"] = maxf(float(p["moist_until"]), end + DAY)
			var rate := float(current["growth"]) * (1.0 if t < float(p["moist_until"]) else float(d["dry_growth"]))
			var before := _stage(species, float(p["growth"]))
			p["growth"] = float(p["growth"]) + days * rate
			var after := _stage(species, float(p["growth"]))
			if after != before:
				var was: String = o["name"]
				o["name"] = species["stages"][after][1]
				o["desc"] = species["stages"][after][2]
				emit("grow", "%s has grown into %s" % [was, o["name"]],
					{"target": o["id"], "stage": after, "world_seconds": int(end)})
			if after == species["stages"].size() - 1 and current["name"] in species["fruit_seasons"]:
				p["ripening"] = float(p["ripening"]) + days
				if float(p["ripening"]) >= float(species["fruit_days"]):
					p["ripening"] = 0.0
					_fruit(o, species, int(end))
		t = end
	grown = maxf(grown, ws)


func _fruit(tree: Dictionary, species: Dictionary, ws: int) -> void:
	var near := 0
	for o in objects.values():
		if o["kind"] == species["fruit"] and o["at"] != null \
				and Vector2(o["at"][0] - tree["at"][0], o["at"][1] - tree["at"][1]).length() <= 2.0:
			near += 1
	if near >= int(species["fruit_max"]):
		return
	var p: Dictionary = tree["plant"]
	var angle := deg_to_rad(fmod(float(p["bore"]) * 137.5, 360.0))
	p["bore"] = int(p["bore"]) + 1
	var fruit := _make(species["fruit"], [tree["at"][0] + 1.2 * cos(angle), tree["at"][1] + 1.2 * sin(angle)])
	emit("fruit", "%s fell from %s" % [fruit["name"], tree["name"]],
		{"target": fruit["id"], "tree": tree["id"], "world_seconds": ws})


func _walk(now: float) -> void:
	if body["walk"] == null or physical:
		return
	var walk: Dictionary = body["walk"]
	var from := Vector2(walk["from"][0], walk["from"][1])
	var to := Vector2(walk["to"][0], walk["to"][1])
	var dist := from.distance_to(to)
	var done := float(d["walk_speed"]) * maxf(0.0, now - float(walk["start"]))
	if done >= dist:
		body["at"] = [to.x, to.y]
		body["walk"] = null
		emit("arrive", "you arrived at %s" % walk["name"], {"target": walk["target"], "at": [r2(to.x), r2(to.y)]})
		return
	var at := from.lerp(to, done / dist if dist > 0.0 else 1.0)
	body["at"] = [at.x, at.y]


# ---------------------------------------------------------------------- where things are

func where(o: Dictionary) -> Array:
	if o["held"]:
		return [body["at"][0], body["at"][1]]
	if o["in"] != null:
		return where(objects[o["in"]])
	return [o["at"][0], o["at"][1]]


func distance(at: Array) -> float:
	return Vector2(at[0] - body["at"][0], at[1] - body["at"][1]).length()


func place_of(at: Array) -> Dictionary:
	var best = null
	var best_d := INF
	var ids := places.keys()
	ids.sort()
	for id in ids:
		var p: Dictionary = places[id]
		var dist := Vector2(p["at"][0] - at[0], p["at"][1] - at[1]).length()
		if dist < best_d:
			best_d = dist
			best = p
	return best


func contents(oid: String) -> Array:
	var ids := []
	for o in objects.values():
		if o["in"] == oid and not o["held"]:
			ids.append(o["id"])
	ids.sort()
	return ids


func visible(now: float) -> Array:
	var far := sight(now)
	var seen := []
	for o in objects.values():
		if o["held"]:
			continue
		var dist := distance(where(o))
		if dist <= far:
			seen.append([r1(dist), o["id"], o])
	seen.sort_custom(func(a, b): return a[0] < b[0] if a[0] != b[0] else a[1] < b[1])
	var result := []
	for entry in seen:
		result.append(entry[2])
	return result


func _describe(o: Dictionary) -> Dictionary:
	var at := where(o)
	var dist := distance(at)
	var entry := {"id": o["id"], "name": o["name"], "kind": o["kind"], "distance": r1(dist),
		"direction": direction(at[0] - body["at"][0], at[1] - body["at"][1]), "reach": dist <= float(d["reach"])}
	if o["in"] != null:
		entry["in"] = o["in"]
	if o["container"] or o["surface"]:
		entry["holds"] = contents(o["id"])
	if o["water"]:
		entry["water"] = true
	return entry


# ---------------------------------------------------------------------- what she perceives

func observe(now: float, recent: Array = []) -> Dictionary:
	var here := place_of(body["at"])
	var holding = null
	if body["holding"] != null:
		var held: Dictionary = objects[body["holding"]]
		holding = {"id": held["id"], "name": held["name"], "water": held["water"]}
	var near := []
	for o in visible(now).slice(0, NEAR_MAX):
		near.append(_describe(o))
	var known := []
	var ids := places.keys()
	ids.sort()
	for id in ids:
		var p: Dictionary = places[id]
		known.append({"id": p["id"], "name": p["name"], "distance": r1(distance(p["at"])),
			"direction": direction(p["at"][0] - body["at"][0], p["at"][1] - body["at"][1])})
	var doing = null
	if body["walk"] != null:
		doing = "walking to %s" % body["walk"]["name"]
	elif body["posture"] != "standing":
		doing = posture_text()
	elif look["open"] == "mirror":
		doing = "at the mirror"
	elif look["open"] != null:
		doing = "at the mirror, choosing your %s" % _part(look["open"])["name"]
	var practised := {}
	for name in skills:
		if skills[name]["tries"] > 0:
			practised[name] = {"tries": skills[name]["tries"], "best": skills[name]["best"]}
	return {"time": time(now), "weather": weather(now),
		"self": {"at": [r2(body["at"][0]), r2(body["at"][1])], "place": here["name"], "place_id": here["id"],
			"facing": body["facing"], "doing": doing, "holding": holding, "skills": practised,
			"look": look_summary()},
		"sight": sight(now), "near": near, "places": known, "cameras": camera_list(), "actions": actions(now),
		"recent": recent.slice(maxi(0, recent.size() - 10))}


func actions(now: float) -> Array:
	var menu := _menu(now)
	if not menu.is_empty() and menu[0]["action"] == "look_around":  # not in the mirror's lists
		# M52: always offered, last, and never past the 30 lines a model is shown
		menu.insert(mini(menu.size(), 29), {"action": "see",
			"says": "look ahead with your own eyes, toward the %s" % body["facing"]})
	return menu


func _menu(now: float) -> Array:
	if look["open"] != null and body["posture"] == "standing" and body["walk"] == null and not _mirror_near().is_empty():
		return _mirror_actions()
	var menu := [{"action": "look_around", "says": "look around"}]
	if body["walk"] != null:
		menu.append({"action": "stop", "says": "stop walking to %s" % body["walk"]["name"]})
		return menu
	var reach := float(d["reach"])
	var close := []
	var far := []
	var seen := visible(now)
	for o in seen:
		if distance(where(o)) <= reach:
			close.append(o)
		else:
			far.append(o)
	var standing: bool = body["posture"] == "standing"
	if not standing:
		menu.append({"action": "get_up", "says": "get up"})
	var mirror := _mirror_near()
	if standing and not mirror.is_empty():
		menu.append({"action": "mirror", "target": mirror["id"], "says": "look in the mirror"})
	if body["holding"] != null:
		var held: Dictionary = objects[body["holding"]]
		menu.append({"action": "place", "target": held["id"], "where": "here",
			"says": "put %s down here" % held["name"]})
		for o in close:
			if (o["container"] or o["surface"]) and o["id"] != held["id"] \
					and contents(o["id"]).size() < int(o["capacity"]):
				menu.append({"action": "place", "target": held["id"], "where": o["id"],
					"says": "put %s %s %s" % [held["name"], "in" if o["container"] else "on", o["name"]]})
		menu.append_array(_hand_actions(held, close))
		if standing:
			menu.append_array(_throw_actions(now, held, seen))
		menu.append({"action": "look_at", "target": held["id"],
			"says": "look closely at %s in your hand" % held["name"]})
	else:
		for o in close.slice(0, OFFER_NEAR):
			if o["portable"]:
				menu.append({"action": "pick_up", "target": o["id"], "says": "pick up %s" % o["name"]})
	for o in (close if standing else []):
		if o["seat"]:
			menu.append({"action": "sit", "target": o["id"], "says": "sit on %s" % o["name"]})
		if o["stand"]:
			menu.append({"action": "balance", "target": o["id"], "says": "stand on %s and balance" % o["name"]})
			menu.append({"action": "practise", "target": o["id"], "says": "practise balancing on %s (%d tries)" % [
				o["name"], int(d["skills"]["balance"]["tries"])]})
	for o in close.slice(0, OFFER_NEAR):
		menu.append({"action": "look_at", "target": o["id"], "says": "look closely at %s" % o["name"]})
	if not standing:
		for o in far.slice(0, OFFER_FAR):
			menu.append({"action": "look_at", "target": o["id"], "says": "look closely at %s" % o["name"]})
		return menu
	menu.append({"action": "sit", "says": "sit down here"})
	menu.append({"action": "lie_down", "says": "lie down here"})
	var loose := far.filter(func(o): return o["in"] == null and o["plant"] != null)  # what she planted first
	loose.append_array(far.filter(func(o): return o["in"] == null and o["plant"] == null))
	for o in loose.slice(0, OFFER_NEAR):
		menu.append({"action": "go_to", "target": o["id"],
			"says": "walk to %s (%.0f m)" % [o["name"], distance(where(o))]})
	var by_distance := places.values()
	by_distance.sort_custom(func(a, b):
		var da := distance(a["at"])
		var db := distance(b["at"])
		return da < db if da != db else a["id"] < b["id"])
	for p in by_distance:
		var dist := distance(p["at"])
		if dist > 1.5:
			menu.append({"action": "go_to", "target": p["id"], "says": "walk to %s (%.0f m)" % [p["name"], dist]})
	menu.append_array(_camera_actions())
	for o in far.slice(0, OFFER_FAR):
		menu.append({"action": "look_at", "target": o["id"], "says": "look closely at %s" % o["name"]})
	return menu


func _recipe(held: Dictionary, other: Dictionary) -> Dictionary:
	for r in d["recipes"]:
		if r["hold"] == held["kind"] and r["with"] == other["kind"]:
			return r
	for r in d["recipes"]:
		if r["with"] == held["kind"] and r["hold"] == other["kind"]:
			return r
	return {}


func _at_water() -> bool:
	var pond: Dictionary = d["pond"]
	return distance(pond["at"]) <= float(pond["radius"]) + float(d["reach"])


func _ahead() -> Array:
	var ahead: Array = AHEAD.get(body["facing"], [0.0, 0.0])
	return [body["at"][0] + ahead[0], body["at"][1] + ahead[1]]


func _soil_problem(at: Array) -> String:
	var pond: Dictionary = d["pond"]
	if Vector2(at[0] - pond["at"][0], at[1] - pond["at"][1]).length() <= float(pond["radius"]):
		return "the ground is under water here"
	for o in plants():
		if Vector2(at[0] - o["at"][0], at[1] - o["at"][1]).length() < float(d["plant_gap"]):
			return "too close to %s" % o["name"]
	return ""


## What the thing in her hand makes possible: breaking, making, planting, filling, watering.
func _hand_actions(held: Dictionary, close: Array) -> Array:
	var menu := []
	var kinds: Dictionary = d["kinds"]
	if d["breaks"].has(held["kind"]) and contents(held["id"]).is_empty():
		var says: String = d["breaks"][held["kind"]]["says"]
		menu.append({"action": "break", "target": held["id"], "says": says.replace("{name}", held["name"])})
	for o in close:
		if o["id"] == held["id"] or o["in"] != null or not contents(o["id"]).is_empty():
			continue
		var r := _recipe(held, o)
		if not r.is_empty():
			menu.append({"action": "make", "target": held["id"], "where": o["id"],
				"says": "make %s from %s and %s" % [kinds[r["makes"]]["name"], held["name"], o["name"]]})
	if kinds.get(held["kind"], {}).get("plants") != null and _soil_problem(_ahead()) == "":
		menu.append({"action": "plant", "target": held["id"], "says": "plant %s here" % held["name"]})
	if held["vessel"]:
		if not held["water"] and _at_water():
			menu.append({"action": "fill", "target": held["id"],
				"says": "fill %s with water from the pond" % held["name"]})
		if held["water"]:
			for o in close:
				if o["plant"] != null:
					menu.append({"action": "water", "target": held["id"], "where": o["id"],
						"says": "water %s from %s" % [o["name"], held["name"]]})
	return menu


# ---------------------------------------------------------------------- what she may do

func act(now: float, request: Dictionary) -> Dictionary:
	var result := _act(now, request)
	if not result.has("error") and not (request["action"] in LOOK_ACTIONS):
		look["open"] = null  # anything else she does takes her away from the mirror's lists
	return result


func _act(now: float, request: Dictionary) -> Dictionary:
	_walk(now)
	grow(now)  # plants are up to this very moment before anything is planted or watered
	var action: String = request["action"]
	var target = request.get("target")
	var place = request.get("where")
	if action == "look_around":
		return {"done": true, "text": "you look around"}
	if action == "see":  # M52: a picture from her eyes is drawn on Aether's side, from this moment's state
		var facing: String = body["facing"]
		emit("see", "you looked ahead toward the %s" % facing, {"facing": facing,
			"at": [r2(body["at"][0]), r2(body["at"][1])]})
		return {"done": true, "text": "you look ahead with your own eyes, toward the %s" % facing}
	if action == "stop":
		if body["walk"] == null:
			return {"done": true, "text": "you are standing still"}
		var name: String = body["walk"]["name"]
		body["walk"] = null
		emit("stop", "you stopped on the way to %s" % name, {"at": [r2(body["at"][0]), r2(body["at"][1])]})
		return {"done": true, "text": "you stop on the way to %s" % name}
	if body["walk"] != null:
		return refuse("WALKING", "walking to %s; stop first or wait" % body["walk"]["name"])
	if action in ["sit", "lie_down", "get_up"]:
		return _posture(now, action, target)
	if body["posture"] != "standing" and action in STANDING_ONLY:
		return refuse("NOT_STANDING", "you are %s; get up first" % posture_text())
	if action == "go_to":
		return _go_to(now, target)
	if action == "look_at":
		return _look_at(now, target)
	if action == "pick_up":
		return _pick_up(now, target)
	if action == "place":
		return _place(now, target, place)
	if action in ["break", "make", "plant", "fill", "water"]:
		if body["holding"] == null:
			return refuse("NOT_HOLDING", "your hands are empty")
		var held: Dictionary = objects[body["holding"]]
		if target != null and target != "" and target != held["id"]:
			return refuse("NOT_HOLDING", "you are holding %s, not that" % held["name"])
		match action:
			"break":
				return _break(held)
			"make":
				return _make_from(now, held, place)
			"plant":
				return _plant(now, held)
			"fill":
				return _fill(held)
			_:
				return _water(now, held, place)
	if action == "throw":
		return _throw(now, target, place)
	if action == "balance":
		return _balance(now, target)
	if action == "practise":
		return _practise(now, target, place)
	if action == "set":
		return _set_controller(target, request.get("params"))
	if action == "camera_place":
		return _camera_place(now)
	if action == "camera_switch":
		return _camera_switch(now, target)
	if action == "camera_take":
		return _camera_take(now, target)
	if action in LOOK_ACTIONS:
		return _look_act(now, action, target, place, request.get("text"))
	return refuse("UNKNOWN_ACTION", action)


# ---------------------------------------------------------------------- M51: sitting, lying, getting up, falling

func posture_text() -> String:
	if body["posture"] == "sitting":
		if body["seat"] != null and objects.has(body["seat"]):
			return "sitting on %s" % objects[body["seat"]]["name"]
		return "sitting on the ground"
	if body["posture"] == "lying":
		return "lying on the ground"
	return "standing"


func _posture(now: float, action: String, target) -> Dictionary:
	if action == "get_up":
		if body["posture"] == "standing":
			return refuse("ALREADY_THERE", "you are already standing")
		var was := posture_text()
		body["posture"] = "standing"
		body["seat"] = null
		emit("posture", "you got up", {"posture": "standing", "was": was})
		return {"done": true, "text": "you get up"}
	if body["posture"] != "standing":
		return refuse("NOT_STANDING", "you are %s; get up first" % posture_text())
	if action == "lie_down":
		body["posture"] = "lying"
		emit("posture", "you lay down on the ground", {"posture": "lying"})
		return {"done": true, "text": "you lie down on the ground"}
	if target != null and target != "":
		if not objects.has(target):
			return refuse("NO_TARGET", "no such thing: %s" % target)
		var o: Dictionary = objects[target]
		if float(o["seat"]) <= 0.0:
			return refuse("NOT_A_SEAT", "you cannot sit on %s" % o["name"])
		if distance(where(o)) > float(d["reach"]):
			return refuse("TOO_FAR", "%s is out of reach" % o["name"])
		body["posture"] = "sitting"
		body["seat"] = o["id"]
		var f = feel(now, o)
		var facts := (" (%s)" % surface_text(f)) if f != null else ""
		emit("posture", "you sat down on %s" % o["name"], {"posture": "sitting", "seat": o["id"], "height": o["seat"]})
		return {"done": true, "text": "you sit down on %s%s" % [o["name"], facts]}
	body["posture"] = "sitting"
	body["seat"] = null
	emit("posture", "you sat down on the ground", {"posture": "sitting", "seat": null, "height": 0.0})
	return {"done": true, "text": "you sit down on the ground"}


## The physics says she is there (physical only).
func arrive(now: float, numbers: Dictionary = {}) -> void:
	if body["walk"] == null:
		return
	var walk: Dictionary = body["walk"]
	body["walk"] = null
	var at: Array = body["at"]
	emit("arrive", "you arrived at %s" % walk["name"], {"target": walk["target"], "at": [r2(at[0]), r2(at[1])],
		"now_ms": roundi(now * 1000.0)}.merged(numbers))


## The physics says she can get no nearer (physical only).
func halt(now: float, numbers: Dictionary = {}) -> void:
	if body["walk"] == null:
		return
	var name: String = body["walk"]["name"]
	body["walk"] = null
	var at: Array = body["at"]
	emit("stop", "you could not get any nearer to %s; something is in the way" % name,
		{"at": [r2(at[0]), r2(at[1])], "now_ms": roundi(now * 1000.0)}.merged(numbers))


## The physics says she fell (physical only). Facts for her, numbers for the log, nothing else: a fall is not
## wired into anything (the M49 rule).
func fall(now: float, numbers: Dictionary = {}) -> void:
	var at: Array = body["at"]
	var was = body["walk"]["name"] if body["walk"] != null else null
	body["walk"] = null
	body["posture"] = "lying"
	body["seat"] = null
	look["open"] = null
	var dropped = null
	if body["holding"] != null:
		var o: Dictionary = objects[body["holding"]]
		o["held"] = false
		o["in"] = null
		o["at"] = [r2(at[0]), r2(at[1])]
		body["holding"] = null
		dropped = o["name"]
	var text := "you lost your balance and fell; you are lying on the ground"
	if dropped != null:
		text += "; %s fell from your hand" % dropped
	emit("fall", text, {"at": [r2(at[0]), r2(at[1])], "on_the_way_to": was, "dropped": dropped,
		"now_ms": roundi(now * 1000.0)}.merged(numbers))


func _break(held: Dictionary) -> Dictionary:
	if not d["breaks"].has(held["kind"]):
		return refuse("NOT_BREAKABLE", "%s does not break" % held["name"])
	if not contents(held["id"]).is_empty():
		return refuse("NOT_BREAKABLE", "%s is not empty" % held["name"])
	var into: Array = d["breaks"][held["kind"]]["into"]
	objects.erase(held["id"])
	body["holding"] = null
	var ids := []
	var names := []
	for i in into.size():
		var piece := _make(into[i], [body["at"][0] + 0.3 * (i - (into.size() - 1) / 2.0), body["at"][1] + 0.3])
		ids.append(piece["id"])
		names.append(piece["name"])
	var listed := " and ".join(PackedStringArray(names))
	emit("break", "you broke %s: %s" % [held["name"], listed], {"target": held["id"], "kind": held["kind"], "into": ids})
	return {"done": true, "text": "%s is now %s, on the ground" % [held["name"], listed]}


func _make_from(now: float, held: Dictionary, place) -> Dictionary:
	if place == null or not objects.has(place):
		return _missing(place)
	var other: Dictionary = objects[place]
	if _unseen(now, other):
		return refuse("NOT_VISIBLE", "you cannot see %s from here" % other["name"])
	if other["id"] == held["id"] or other["held"]:
		return refuse("NO_RECIPE", "it takes two things")
	if distance(where(other)) > float(d["reach"]):
		return refuse("TOO_FAR", "%s is out of reach" % other["name"])
	var r := _recipe(held, other)
	if r.is_empty() or other["in"] != null or not contents(other["id"]).is_empty() or not contents(held["id"]).is_empty():
		return refuse("NO_RECIPE", "nothing comes of %s and %s" % [held["name"], other["name"]])
	var at: Array = [other["at"][0], other["at"][1]]
	objects.erase(held["id"])
	objects.erase(other["id"])
	body["holding"] = null
	var thing := _make(r["makes"], at)
	emit("make", "you made %s from %s and %s" % [thing["name"], held["name"], other["name"]],
		{"target": thing["id"], "kind": thing["kind"], "frm": [held["id"], other["id"]], "at": [r2(at[0]), r2(at[1])]})
	return {"done": true, "text": "you made %s; it lies where %s was" % [thing["name"], other["name"]]}


func _plant(now: float, held: Dictionary) -> Dictionary:
	var species_name = d["kinds"].get(held["kind"], {}).get("plants")
	if species_name == null:
		return refuse("NOT_PLANTABLE", "%s will not grow" % held["name"])
	var at := _ahead()
	var problem := _soil_problem(at)
	if problem != "":
		return refuse("NO_ROOM", problem)
	var species: Dictionary = d["plants"][species_name]
	objects.erase(held["id"])
	body["holding"] = null
	var plant := _make("plant", at)
	plant["name"] = species["stages"][0][1]
	plant["desc"] = species["stages"][0][2]
	var ws := world_seconds(now)
	plant["plant"] = {"species": species_name, "growth": 0.0, "moist_until": ws, "ripening": 0.0, "bore": 0,
		"planted": int(ws)}
	emit("plant", "you planted %s" % held["name"], {"target": plant["id"], "seed": held["id"],
		"species": species_name, "at": [r2(at[0]), r2(at[1])]})
	return {"done": true, "text": "you planted %s in the ground in front of you" % held["name"]}


func _fill(held: Dictionary) -> Dictionary:
	if not held["vessel"]:
		return refuse("NO_WATER", "%s cannot hold water" % held["name"])
	if held["water"]:
		return refuse("NO_WATER", "%s is already full" % held["name"])
	if not _at_water():
		return refuse("TOO_FAR", "there is no water within reach")
	held["water"] = true
	emit("fill", "you filled %s at the pond" % held["name"], {"target": held["id"]})
	return {"done": true, "text": "%s is full of water" % held["name"]}


func _water(now: float, held: Dictionary, place) -> Dictionary:
	if not held["vessel"] or not held["water"]:
		return refuse("NO_WATER", "there is no water in %s" % held["name"])
	if place == null or not objects.has(place):
		return _missing(place)
	var plant: Dictionary = objects[place]
	if plant["plant"] == null:
		return refuse("NOT_A_PLANT", "%s is not something you planted" % plant["name"])
	if _unseen(now, plant):
		return refuse("NOT_VISIBLE", "you cannot see %s from here" % plant["name"])
	if distance(where(plant)) > float(d["reach"]):
		return refuse("TOO_FAR", "%s is out of reach" % plant["name"])
	held["water"] = false
	plant["plant"]["moist_until"] = maxf(float(plant["plant"]["moist_until"]), world_seconds(now) + DAY)
	emit("water", "you watered %s" % plant["name"], {"target": plant["id"], "vessel": held["id"]})
	return {"done": true, "text": "you pour the water onto %s; the soil is dark and wet" % plant["name"]}


# ---------------------------------------------------------------------- her body: touch, throwing, balance

## What her hand can tell of a thing, as facts; null for what has no entry in `feel`.
func feel(now: float, o: Dictionary):
	if not d["feel"].has(o["kind"]):
		return null
	var f: Array = d["feel"][o["kind"]]
	var w := weather(now)
	return {"mass": float(o["mass"] if o["mass"] != null else f[0]), "texture": f[1], "hard": f[2],
		"temp_c": w["temp_c"], "wet": w["kind"] in ["rain", "snow"] or bool(o["water"])}


## What sitting on a thing tells: its surface, not its weight.
static func surface_text(f: Dictionary) -> String:
	var t := float(f["temp_c"])
	var warmth := "cold" if t < 8 else ("cool" if t < 18 else "warm")
	return "%s, %s, %s" % [f["texture"], f["hard"], warmth] + (", wet" if f["wet"] else "")


static func feel_text(f: Dictionary) -> String:
	var mass: float = f["mass"]
	var weight := ("%d g" % int(mass * 1000.0 + 0.5)) if mass < 1.0 else ("%.1f kg" % mass)
	var warmth := "cold" if f["temp_c"] < 8 else ("cool" if f["temp_c"] < 18 else "warm")
	return "%s, %s, %s, %s" % [weight, f["texture"], f["hard"], warmth] + (", wet" if f["wet"] else "")


func _throwable(now: float, held: Dictionary):
	var f = feel(now, held)
	if f == null or f["mass"] > float(d["skills"]["throw"]["max_mass"]) or not contents(held["id"]).is_empty():
		return null
	return f


func _throw_actions(now: float, held: Dictionary, seen: Array) -> Array:
	var spec: Dictionary = d["skills"]["throw"]
	var menu := []
	if _throwable(now, held) == null:
		return menu
	var marks := []
	for o in seen:
		var dist := distance(where(o))
		if o["mark"] and dist >= float(spec["min_range"]) and dist <= float(spec["max_range"]) and marks.size() < 2:
			marks.append(o)
	for o in marks:
		menu.append({"action": "throw", "target": held["id"], "where": o["id"],
			"says": "throw %s at %s (%.0f m)" % [held["name"], o["name"], distance(where(o))]})
	if not marks.is_empty():
		menu.append({"action": "practise", "target": held["id"], "where": marks[0]["id"],
			"says": "practise throwing %s at %s (%d tries)" % [held["name"], marks[0]["name"], int(spec["tries"])]})
	return menu


## What a throw needs, or a refusal (a dictionary with "error").
func _throw_setup(now: float, target, place) -> Dictionary:
	if body["holding"] == null:
		return refuse("NOT_HOLDING", "your hands are empty")
	var held: Dictionary = objects[body["holding"]]
	if target != null and target != "" and target != held["id"]:
		return refuse("NOT_HOLDING", "you are holding %s, not that" % held["name"])
	var f = _throwable(now, held)
	if f == null:
		return refuse("NOT_THROWABLE", "%s is not something to throw" % held["name"])
	if place == null or not objects.has(place):
		return _missing(place)
	var mark: Dictionary = objects[place]
	if _unseen(now, mark):
		return refuse("NOT_VISIBLE", "you cannot see %s from here" % mark["name"])
	var spec: Dictionary = d["skills"]["throw"]
	var dist := distance(where(mark))
	if dist < float(spec["min_range"]) or dist > float(spec["max_range"]):
		return refuse("OUT_OF_RANGE", "%s is %.0f m away; a throw is for %d to %d m" % [mark["name"], dist,
			int(spec["min_range"]), int(spec["max_range"])])
	var grip := float(d["body"]["grip"]) * (float(d["body"]["wet_grip"]) if f["wet"] else 1.0)
	return {"held": held, "mark": mark, "feel": f, "distance": dist, "grip": grip}


func _throw(now: float, target, place) -> Dictionary:
	var s := _throw_setup(now, target, place)
	if s.has("error"):
		return s
	var held: Dictionary = s["held"]
	var mark: Dictionary = s["mark"]
	var dist: float = s["distance"]
	var skill: Dictionary = skills["throw"]
	var r: Dictionary = B.throw(d["body"], skill["params"], s["feel"]["mass"], s["grip"], dist, int(d["seed"]),
		1000 + skill["uses"])
	skill["uses"] += 1
	var to := where(mark)
	var ux: float = (to[0] - body["at"][0]) / dist
	var uz: float = (to[1] - body["at"][1]) / dist
	var flew: float = r["distance"]
	var near := float(d["skills"]["throw"]["hit"])
	var hit: bool = absf(flew - dist) < near and absf(r["aside"]) < near
	var along := dist - 0.5 if hit else flew
	var edge := float(d["size"]) / 2.0 - 0.5
	var at := [B.clip(body["at"][0] + ux * along - uz * r["aside"], -edge, edge),
		B.clip(body["at"][1] + uz * along + ux * r["aside"], -edge, edge)]
	held["held"] = false
	held["at"] = at
	body["holding"] = null
	body["facing"] = direction(ux, uz)
	var how := "hit it"
	if not hit:
		how = ("landed %.1f m short" % (dist - flew)) if flew < dist else ("landed %.1f m past it" % (flew - dist))
	var text := "%s towards %s: it flew %.1f m and %s" % [held["name"], mark["name"], flew, how]
	if r["slipped"]:
		text += " (it slipped from your hand before you let go)"
	emit("throw", "you threw " + text, {"target": held["id"], "where": mark["id"], "at": [r2(at[0]), r2(at[1])],
		"distance": r2(flew), "wanted": r2(dist), "hit": hit, "slipped": r["slipped"], "ticks": r["ticks"],
		"release_speed": r2(r["release_speed"]), "grip_peak": r2(r["grip_peak"]), "grip_limit": r2(s["grip"]),
		"landing_impulse": r2(r["landing_impulse"])})
	return {"done": true, "text": "you throw " + text}


func _stand_setup(now: float, target) -> Dictionary:
	if target == null or not objects.has(target):
		return _missing(target)
	var o: Dictionary = objects[target]
	if _unseen(now, o):
		return refuse("NOT_VISIBLE", "you cannot see %s from here" % o["name"])
	if not o["stand"]:
		return refuse("NOT_STANDABLE", "%s is not something to stand on" % o["name"])
	if distance(where(o)) > float(d["reach"]):
		return refuse("TOO_FAR", "%s is out of reach" % o["name"])
	return {"on": o, "wind": 0.5 if weather(now)["kind"] == "windy" else 0.0}


func _balance(now: float, target) -> Dictionary:
	var s := _stand_setup(now, target)
	if s.has("error"):
		return s
	var o: Dictionary = s["on"]
	var skill: Dictionary = skills["balance"]
	var r: Dictionary = B.balance(d["body"], d["skills"]["balance"], skill["params"], s["wind"], int(d["seed"]),
		1000 + skill["uses"])
	skill["uses"] += 1
	var text := "on %s and kept your balance for %.1f s" % [o["name"], r["seconds"]]
	text += ", then stepped down" if r["fell"] else ", the whole try"
	emit("balance", "you stood " + text, {"target": o["id"], "seconds": r2(r["seconds"]), "fell": r["fell"],
		"edge_ticks": r["edge_ticks"], "effort": r2(r["effort"]), "step_impulse": r2(r["step_impulse"]),
		"impulse_over_limit": r["over_limit"], "wind": s["wind"]})
	return {"done": true, "text": "you stood " + text}


func _practise(now: float, target, place) -> Dictionary:
	var world_seed := int(d["seed"])
	var name := "balance"
	var data := {}
	var text := ""
	var r: Dictionary
	var first: float
	var best: float
	if (place != null and place != "") or (body["holding"] != null and target == body["holding"]):
		var s := _throw_setup(now, target, place)
		if s.has("error"):
			return s
		name = "throw"
		var spec: Dictionary = d["skills"]["throw"]
		var mass: float = s["feel"]["mass"]
		var grip: float = s["grip"]
		var dist: float = s["distance"]
		r = B.practise(spec, skills[name]["params"], int(spec["tries"]), world_seed, skills[name]["tries"],
			func(p, k): return B.throw(d["body"], p, mass, grip, dist, world_seed, k))
		first = r2(-r["first"])
		best = r2(-r["best"])
		text = "throwing %s at %s %d times: now %.1f m off on average (before: %.1f m)" % [s["held"]["name"],
			s["mark"]["name"], int(spec["tries"]), best, first]
		data = {"target": s["held"]["id"], "where": s["mark"]["id"], "wanted": r2(dist), "mass": mass}
	else:
		var s := _stand_setup(now, target)
		if s.has("error"):
			return s
		var spec: Dictionary = d["skills"]["balance"]
		var wind: float = s["wind"]
		r = B.practise(spec, skills[name]["params"], int(spec["tries"]), world_seed, skills[name]["tries"],
			func(p, k): return B.balance(d["body"], spec, p, wind, world_seed, k))
		first = r2(r["first"])
		best = r2(r["best"])
		text = "balancing on %s %d times: now %.1f s of %.0f on average (before: %.1f s)" % [s["on"]["name"],
			int(spec["tries"]), best, float(spec["seconds"]), first]
		data = {"target": s["on"]["id"], "wind": wind}
	var tries := int(d["skills"][name]["tries"])
	skills[name]["params"] = r["params"]
	skills[name]["tries"] += tries
	skills[name]["best"] = best
	data.merge({"skill": name, "tries": tries, "first": first, "best": best, "kept": r["kept"],
		"params": r["params"].duplicate(), "slipped": r["flags"]["slipped"], "fell": r["flags"]["fell"],
		"impulse_over_limit": r["flags"]["over_limit"]})
	emit("practise", "you practised " + text, data)
	return {"done": true, "text": "you practise " + text}


## Her own numbers for a controller (not on the menu; for when she writes controllers herself).
func _set_controller(target, numbers) -> Dictionary:
	if target == null or not skills.has(target):
		return refuse("NO_TARGET", "no such skill")
	var spec: Dictionary = d["skills"][target]["params"]
	var names: Array = spec.keys()
	names.sort()
	if typeof(numbers) != TYPE_DICTIONARY or numbers.is_empty():
		return refuse("BAD_REQUEST", "numbers for: " + ", ".join(PackedStringArray(names)))
	for name in numbers:
		if not spec.has(name):
			return refuse("BAD_REQUEST", "numbers for: " + ", ".join(PackedStringArray(names)))
	var params: Dictionary = skills[target]["params"]
	for name in numbers:
		params[name] = B.r4(B.clip(float(numbers[name]), float(spec[name][0]), float(spec[name][1])))
	emit("controller", "you set the numbers of your %s controller" % target, {"skill": target, "params": params.duplicate()})
	return {"done": true, "text": "you set the numbers of your %s controller" % target, "params": params.duplicate()}


# ---------------------------------------------------------------------- M52: the mirror and her look

## Which characters a name or pronouns may have: letters and digits (any script), ' - . /; no punctuation that
## could look like a menu, no controls, no invisible or private characters, no emoji.
static func text_allowed(c: int) -> bool:
	if (c >= 0x30 and c <= 0x39) or (c >= 0x41 and c <= 0x5A) or (c >= 0x61 and c <= 0x7A) or c in [0x27, 0x2D, 0x2E, 0x2F]:
		return true
	if c < 0xC0:
		return false
	for r in TEXT_BARRED:
		if c >= r[0] and c <= r[1]:
			return false
	return true


## Her words for a name or pronouns, made safe to show: kept characters only, any run of spaces as one space,
## at most `cap` characters. Empty when nothing is left that is a letter or a digit.
static func clean_text(raw: String, cap: int) -> String:
	var out := ""
	var space := false
	for i in raw.length():
		var c := raw.unicode_at(i)
		if c in [0x20, 0x09, 0x0A, 0x0D, 0x3000]:
			space = true
			continue
		if not text_allowed(c):
			continue
		if space and out != "":
			out += " "
		space = false
		out += String.chr(c)
	out = out.left(cap)
	while out.ends_with(" "):
		out = out.left(out.length() - 1)
	for i in out.length():
		if not (out.unicode_at(i) in [0x27, 0x2D, 0x2E, 0x2F]):
			return out
	return ""


func _part(pid) -> Dictionary:
	for p in d["look"]["parts"]:
		if p["id"] == pid:
			return p
	return refuse("NO_TARGET", "no such part of your look: %s" % (str(pid) if pid != null else "?"))


func _options(part: Dictionary) -> Array:
	if typeof(part["options"]) == TYPE_STRING:
		return d["look"]["colours"]
	return part["options"]


func _option(part: Dictionary, oid) -> Dictionary:
	for o in _options(part):
		if o["id"] == oid:
			return o
	return refuse("NO_TARGET", "no such %s: %s" % [part["name"], str(oid) if oid != null else "?"])


## Each part as it shows: her own choice, else what her presentation fills in, else null.
func look_now() -> Dictionary:
	var parts: Dictionary = look["parts"]
	var pres = parts.get("presentation")
	var fill: Dictionary = d["look"]["presentations"].get(pres if pres != null else "", {})
	var now_look := {}
	for p in d["look"]["parts"]:
		now_look[p["id"]] = parts[p["id"]] if parts[p["id"]] != null else fill.get(p["id"])
	return now_look


## Her look in simple words, without judgement: "short black hair, green eyes, a blue scarf".
func look_text() -> String:
	var now_look := look_now()
	var said := []
	for part in d["look"]["parts"]:
		if part.get("colour_of") != null:
			continue
		var colour := ""
		for other in d["look"]["parts"]:
			if other.get("colour_of") == part["id"] and now_look[other["id"]] != null:
				colour = _option(other, now_look[other["id"]])["name"] + " "
		var text := ""
		if now_look[part["id"]] != null:
			var o := _option(part, now_look[part["id"]])
			text = o["says"] if o.has("says") else part.get("says", "{name}")
			text = text.replace("{name}", o["name"]).replace("{c}", colour)
		elif colour != "" and part.has("bare"):
			text = part["bare"].replace("{c}", colour)
		if text != "":
			said.append(text)
	return ", ".join(said)


func look_summary() -> Dictionary:
	var chosen: bool = look["name"] != null or look["pronouns"] != null
	for v in look["parts"].values():
		if v != null:
			chosen = true
	return {"chosen": chosen, "says": look_text(), "name": look["name"], "pronouns": look["pronouns"],
		"presentation": look["parts"].get("presentation")}


func _mirror_near() -> Dictionary:
	var reach := float(d["reach"])
	var best := {}
	var best_d := 0.0
	for o in objects.values():
		if not o["mirror"] or o["held"]:
			continue
		var dist := distance(where(o))
		if dist > reach:
			continue
		if best.is_empty() or dist < best_d or (dist == best_d and o["id"] < best["id"]):
			best = o
			best_d = dist
	return best


## The mirror's lists: the parts (one line each), or one part's options. Never all options at once.
func _mirror_actions() -> Array:
	var now_look := look_now()
	var menu := []
	if look["open"] == "mirror":
		menu.append({"action": "mirror", "says": "look in the mirror again"})
		for part in d["look"]["parts"]:
			var v = now_look[part["id"]]
			var state: String = "not chosen yet"
			if v != null:
				state = "now: " + _option(part, v)["name"]
				if look["parts"][part["id"]] == null:
					state += ", from your presentation"
			menu.append({"action": "look_choose", "target": part["id"],
				"says": "change your %s (%s)" % [part["name"], state]})
		for pair in [["name", "the name you go by"], ["pronouns", "your pronouns"]]:
			var state: String = "not chosen yet" if look[pair[0]] == null else "now: %s" % look[pair[0]]
			menu.append({"action": "look_text", "target": pair[0], "words": pair[0],
				"says": "say %s (%s)" % [pair[1], state]})
		menu.append({"action": "look_back", "says": "step away from the mirror"})
		return menu
	var part := _part(look["open"])
	for o in _options(part):
		var mark: String = " (as now)" if look["parts"][part["id"]] == o["id"] else ""
		menu.append({"action": "look_set", "target": part["id"], "where": o["id"],
			"says": "%s: %s%s" % [part["name"], o["name"], mark]})
	menu.append({"action": "look_back", "says": "leave your %s as it is" % part["name"]})
	return menu


func mirror_text() -> String:
	var height := float(d["look"]["height_m"])
	var said := look_text()
	var text := ""
	if said != "":
		text = "In the mirror you see yourself: %s; about %.2f m tall." % [said, height]
	else:
		text = ("In the mirror you see yourself: a white figure made of simple shapes, about %.2f m tall; nothing "
			+ "about your look is chosen yet.") % height
	var now_look := look_now()
	var filled := []
	for p in d["look"]["parts"]:
		if look["parts"][p["id"]] == null and now_look[p["id"]] != null:
			filled.append(p["name"])
	if look["parts"].get("presentation") != null:
		text += " Presentation: " + _option(_part("presentation"), look["parts"]["presentation"])["name"]
		text += (" (it fills in what you have not chosen: %s)." % ", ".join(filled)) if not filled.is_empty() else "."
	if look["name"] != null:
		text += " You go by %s." % look["name"]
	if look["pronouns"] != null:
		text += " Your pronouns: %s." % look["pronouns"]
	return text


func _look_act(now: float, action: String, target, place, words) -> Dictionary:
	if action == "look_back":
		if look["open"] != null and look["open"] != "mirror":
			look["open"] = "mirror"
			return {"done": true, "text": "you leave it as it is"}
		look["open"] = null
		return {"done": true, "text": "you step away from the mirror"}
	var mirror := _mirror_near()
	if mirror.is_empty():
		return refuse("NO_MIRROR", "there is no mirror within reach")
	if action == "mirror":
		if target != null and target != "" and target != mirror["id"]:
			if not objects.has(target):
				return _missing(target)
			var o: Dictionary = objects[target]
			if not o["mirror"]:
				return refuse("NO_MIRROR", "%s is not a mirror" % o["name"])
			if distance(where(o)) > float(d["reach"]):
				return refuse("TOO_FAR", "%s is out of reach" % o["name"])
			mirror = o
		var at := where(mirror)
		if distance(at) >= 0.5:
			body["facing"] = direction(at[0] - body["at"][0], at[1] - body["at"][1])
		look["open"] = "mirror"
		var text := mirror_text()
		emit("mirror", "you looked in the mirror", {"target": mirror["id"], "look": look_now(), "name": look["name"],
			"pronouns": look["pronouns"]})
		return {"done": true, "text": text, "mirror": mirror["id"]}
	if action == "look_choose":
		var part := _part(target)
		if part.has("error"):
			return part
		look["open"] = part["id"]
		return {"done": true, "text": "you look at your %s in the mirror" % part["name"]}
	var ws := r2(world_seconds(now))
	if action == "look_set":
		var part := _part(target)
		if part.has("error"):
			return part
		var option := _option(part, place)
		if option.has("error"):
			return option
		var old = look["parts"][part["id"]]
		if old == option["id"]:
			return refuse("ALREADY_THERE", "your %s is already %s" % [part["name"], option["name"]])
		look["parts"][part["id"]] = option["id"]
		look["open"] = "mirror"
		var said := ""
		if old == null:
			said = "you chose %s for your %s" % [option["name"], part["name"]]
		else:
			said = "you changed your %s from %s to %s" % [part["name"], _option(part, old)["name"], option["name"]]
		emit("look", said, {"part": part["id"], "old": old, "new": option["id"], "world_seconds": ws})
		return {"done": true, "text": said}
	# look_text: a name or pronouns, in her own words
	if not (target in ["name", "pronouns"]):
		return refuse("NO_TARGET", "a name or pronouns")
	var cap := int(d["look"]["text_max"][target])
	var cleaned := clean_text(words if typeof(words) == TYPE_STRING else "", cap)
	if cleaned == "":
		return refuse("BAD_TEXT", "say the %s in letters or digits, at most %d" % [target, cap])
	var before = look[target]
	if before == cleaned:
		return refuse("ALREADY_THERE", "your %s is already %s" % [target, cleaned])
	look[target] = cleaned
	look["open"] = "mirror"
	var told: String = "you chose %s for your %s" % [cleaned, target]
	if before != null:
		told = "you changed your %s from %s to %s" % [target, before, cleaned]
	emit("look", told, {"part": target, "old": before, "new": cleaned, "world_seconds": ws})
	return {"done": true, "text": told}


# ---------------------------------------------------------------------- cameras: hers, and the one monitor

## The monitor first (the user's; always on; not hers to switch), then her own in the order made.
func camera_list() -> Array:
	var listed := [{"id": "monitor", "name": d["monitor"]["name"], "on": true, "yours": false}]
	var own := cameras.values()
	own.sort_custom(func(a, b): return a["n"] < b["n"])
	for c in own:
		listed.append({"id": c["id"], "name": c["name"], "on": c["on"], "yours": true, "place": c["place"],
			"distance": r1(distance(c["at"]))})
	return listed


func _camera_actions() -> Array:
	var menu := []
	if cameras.size() < int(d["cameras"]["max"]):
		menu.append({"action": "camera_place", "says": "set up a camera here, looking %s" % body["facing"]})
	var listed := camera_list()
	for c in listed.slice(1):
		menu.append({"action": "camera_switch", "target": c["id"],
			"says": "switch %s (at %s) %s" % [c["name"], c["place"], "off" if c["on"] else "on"]})
		if c["distance"] <= float(d["reach"]):
			menu.append({"action": "camera_take", "target": c["id"], "says": "take %s down" % c["name"]})
	return menu


func _camera_event(now: float, c: Dictionary, change: String, text: String) -> void:
	emit("camera", text, {"camera": c["id"], "change": change, "on": c["on"], "at": [r2(c["at"][0]), r2(c["at"][1])],
		"height": c["height"], "yaw": c["yaw"], "pitch": c["pitch"], "world_seconds": r2(world_seconds(now))})


func _camera_place(now: float) -> Dictionary:
	var spec: Dictionary = d["cameras"]
	if cameras.size() >= int(spec["max"]):
		return refuse("FULL", "you have %d cameras out; take one down first" % int(spec["max"]))
	cams += 1
	var c := {"id": "cam-%d" % cams, "n": cams, "name": "camera %d" % cams,
		"at": [r2(body["at"][0]), r2(body["at"][1])], "height": float(spec["height"]),
		"yaw": COMPASS.find(body["facing"]) * 45, "pitch": float(spec["pitch"]), "facing": body["facing"],
		"place": place_of(body["at"])["name"], "on": true}
	cameras[c["id"]] = c
	var text := "%s at %s, looking %s; it is on" % [c["name"], c["place"], c["facing"]]
	_camera_event(now, c, "place", "you set up " + text)
	return {"done": true, "text": "you set up " + text}


func _camera(target) -> Dictionary:
	if target != null and target == "monitor":
		return refuse("NOT_ALLOWED", "the monitor is not yours to switch or move; it is always on")
	if target == null or not cameras.has(target):
		return refuse("NO_TARGET", "no such camera: %s" % (str(target) if target != null else "?"))
	return cameras[target]


func _camera_switch(now: float, target) -> Dictionary:
	var c := _camera(target)
	if c.has("error"):
		return c
	c["on"] = not c["on"]
	var word := "on" if c["on"] else "off"
	_camera_event(now, c, word, "you switched %s %s" % [c["name"], word])
	return {"done": true, "text": "you switch %s %s" % [c["name"], word]}


func _camera_take(now: float, target) -> Dictionary:
	var c := _camera(target)
	if c.has("error"):
		return c
	if distance(c["at"]) > float(d["reach"]):
		return refuse("TOO_FAR", "%s is out of reach" % c["name"])
	c["on"] = false
	cameras.erase(c["id"])
	_camera_event(now, c, "take", "you took %s down" % c["name"])
	return {"done": true, "text": "you take %s down" % c["name"]}


func _missing(oid) -> Dictionary:
	return refuse("NO_TARGET", "no such thing: %s" % str(oid))


func _unseen(now: float, o: Dictionary) -> bool:
	if o["held"]:
		return false
	for v in visible(now):
		if v["id"] == o["id"]:
			return false
	return true


func _go_to(now: float, target) -> Dictionary:
	var to: Array
	var name: String
	if target != null and places.has(target):
		var p: Dictionary = places[target]
		to = [float(p["at"][0]), float(p["at"][1])]
		name = p["name"]
	else:
		if target == null or not objects.has(target):
			return _missing(target)
		var o: Dictionary = objects[target]
		if o["held"]:
			return refuse("ALREADY_THERE", "you are holding it")
		if _unseen(now, o):
			return refuse("NOT_VISIBLE", "you cannot see %s from here" % o["name"])
		var at := where(o)
		var away := Vector2(body["at"][0] - at[0], body["at"][1] - at[1])
		if away.length() < 0.000001:
			to = at
		else:
			away = away.normalized()  # stop within reach, on this side of it
			to = [at[0] + away.x, at[1] + away.y]
		name = o["name"]
	var dist := distance(to)
	if dist < 0.3:
		return refuse("ALREADY_THERE", "you are already at %s" % name)
	body["facing"] = direction(to[0] - body["at"][0], to[1] - body["at"][1])
	body["walk"] = {"from": [body["at"][0], body["at"][1]], "to": to, "start": now, "target": target, "name": name}
	var seconds := dist / float(d["walk_speed"])
	emit("move", "you set off towards %s" % name, {"target": target, "frm": [r2(body["at"][0]), r2(body["at"][1])],
		"to": [r2(to[0]), r2(to[1])], "speed": d["walk_speed"]})
	return {"done": false, "text": "you walk towards %s, about %.0f s" % [name, seconds], "seconds": r1(seconds)}


func _look_at(now: float, target) -> Dictionary:
	if target == null or not objects.has(target):
		return _missing(target)
	var o: Dictionary = objects[target]
	if _unseen(now, o):
		return refuse("NOT_VISIBLE", "you cannot see %s from here" % o["name"])
	var at := where(o)
	if not o["held"] and distance(at) >= 0.5:
		body["facing"] = direction(at[0] - body["at"][0], at[1] - body["at"][1])
	var detail := _describe(o)
	detail["desc"] = o["desc"]
	if time(now)["light"] < 0.2 and not o["held"] and distance(at) > 2.0:
		detail["desc"] = "too dark to make out more than its shape"
	if o["plant"] != null:
		var moist: bool = world_seconds(now) < float(o["plant"]["moist_until"])
		detail["desc"] += "; the soil around it is " + ("moist" if moist else "dry")
	if o["vessel"]:
		detail["desc"] += ", full of water" if o["water"] else ", empty"
	if o["held"]:
		detail["held"] = true
	if o["container"] or o["surface"]:
		var names := []
		for id in contents(o["id"]):
			names.append(objects[id]["name"])
		detail["holds"] = names
	emit("look_at", "", {"target": o["id"]})
	return {"done": true, "text": "%s: %s" % [o["name"], detail["desc"]], "detail": detail}


func _pick_up(now: float, target) -> Dictionary:
	if target == null or not objects.has(target):
		return _missing(target)
	var o: Dictionary = objects[target]
	if o["held"]:
		return refuse("ALREADY_THERE", "you are already holding it")
	if _unseen(now, o):
		return refuse("NOT_VISIBLE", "you cannot see %s from here" % o["name"])
	if not o["portable"]:
		return refuse("NOT_PORTABLE", "%s cannot be carried" % o["name"])
	if body["holding"] != null:
		return refuse("HANDS_FULL", "you are holding %s" % objects[body["holding"]]["name"])
	if distance(where(o)) > float(d["reach"]):
		return refuse("TOO_FAR", "%s is out of reach" % o["name"])
	var was = o["in"]
	o["held"] = true
	o["in"] = null
	o["at"] = null
	body["holding"] = o["id"]
	var felt = feel(now, o)
	emit("pick_up", "you picked up %s" % o["name"], {"target": o["id"], "frm": was, "feel": felt})
	return {"done": true, "text": "you pick up %s" % o["name"] + ((": " + feel_text(felt)) if felt != null else "")}


func _place(now: float, target, place) -> Dictionary:
	if body["holding"] == null:
		return refuse("NOT_HOLDING", "your hands are empty")
	var held: Dictionary = objects[body["holding"]]
	if target != null and target != "" and target != held["id"]:
		return refuse("NOT_HOLDING", "you are holding %s, not that" % held["name"])
	if place == null or place == "" or place == "here":
		held["at"] = _ahead()
		held["in"] = null
		held["held"] = false
		body["holding"] = null
		emit("place", "you put %s down" % held["name"], {"target": held["id"], "where": "here",
			"at": [r2(held["at"][0]), r2(held["at"][1])]})
		return {"done": true, "text": "you put %s down" % held["name"]}
	if not objects.has(place):
		return _missing(place)
	var box: Dictionary = objects[place]
	if box["id"] == held["id"]:
		return refuse("NOT_ALLOWED", "it cannot go into itself")
	if not (box["container"] or box["surface"]):
		return refuse("NOT_A_CONTAINER", "nothing can be put on or in %s" % box["name"])
	if _unseen(now, box):
		return refuse("NOT_VISIBLE", "you cannot see %s from here" % box["name"])
	if distance(where(box)) > float(d["reach"]):
		return refuse("TOO_FAR", "%s is out of reach" % box["name"])
	if contents(box["id"]).size() >= int(box["capacity"]):
		return refuse("FULL", "%s has no room" % box["name"])
	held["in"] = box["id"]
	held["at"] = null
	held["held"] = false
	body["holding"] = null
	var word := "in" if box["container"] else "on"
	emit("place", "you put %s %s %s" % [held["name"], word, box["name"]], {"target": held["id"], "where": box["id"]})
	return {"done": true, "text": "you put %s %s %s" % [held["name"], word, box["name"]]}
