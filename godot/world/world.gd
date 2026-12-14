extends RefCounted
## The world's rules (M45). The same rules as src/aether/world/rules.py, which is the reference: a change
## goes into both, and scripts/world_smoke.py runs the same visit against either.
##
## x is east, z is south (north is -z). `now` is real unix time, passed in. What cannot be done is
## answered as {"error": CODE, "message": ...}.

const DAY := 86400.0
const COMPASS := ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]
const NEAR_MAX := 12
const OFFER_NEAR := 6
const OFFER_FAR := 4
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


func _init(definition: Dictionary, now: float, state = null) -> void:
	d = definition
	if state != null:
		epoch = float(state["epoch"])
		start_world = float(state["start_world"])
		objects = state["objects"].duplicate(true)
		body = state["body"].duplicate(true)
		for o in objects.values():
			o["capacity"] = int(o["capacity"])
	else:
		epoch = now
		start_world = float(d.get("start_hour", 6)) * 3600.0
		for o in d["objects"]:
			var at = null
			if o.has("at"):
				at = [float(o["at"][0]), float(o["at"][1])]
			objects[o["id"]] = {
				"id": o["id"], "kind": o["kind"], "name": o["name"], "desc": o.get("desc", ""),
				"portable": bool(o.get("portable", false)), "container": bool(o.get("container", false)),
				"surface": bool(o.get("surface", false)), "capacity": int(o.get("capacity", 0)),
				"at": at, "in": o.get("in"), "held": false}
		body = {"at": [float(d["spawn"][0]), float(d["spawn"][1])], "holding": null, "facing": "north",
			"walk": null}
	for p in d["places"]:
		places[p["id"]] = p


static func refuse(code: String, message: String = "") -> Dictionary:
	return {"error": code, "message": message}


static func r2(x: float) -> float:
	return snappedf(x, 0.01)


static func r1(x: float) -> float:
	return snappedf(x, 0.1)


# ---------------------------------------------------------------------- state

func state() -> Dictionary:
	return {"epoch": epoch, "start_world": start_world, "objects": objects.duplicate(true),
		"body": body.duplicate(true)}


func emit(kind: String, text: String = "", data: Dictionary = {}) -> void:
	out.append({"kind": kind, "text": text, "data": data})


func drain() -> Array:
	var events := out
	out = []
	return events


# ---------------------------------------------------------------------- time and weather

static func phase(hour: float) -> String:
	if hour < 5.0 or hour >= 20.0:
		return "night"
	if hour < 7.0:
		return "dawn"
	if hour < 18.0:
		return "day"
	return "dusk"


static func weather_kind(spell: int, world_seed: int, kinds: Array) -> String:
	var x: int = (spell + world_seed * 7919) & 0xFFFFFFFF
	for i in 2:
		x ^= x >> 16
		x = (x * 0x45D9F3B) & 0xFFFFFFFF
	x ^= x >> 16
	return kinds[x % kinds.size()]


static func sun(hour: float) -> float:
	return sin(PI * (hour - 6.0) / 12.0)


static func light(hour: float, kind: String) -> float:
	var level := sqrt(maxf(0.0, sun(hour)))
	level *= float({"cloudy": 0.8, "rain": 0.6, "fog": 0.7}.get(kind, 1.0))
	return r2(maxf(0.05, level))


static func temperature(hour: float, kind: String) -> int:
	var t := 15.0 + 6.0 * sin(PI * (hour - 9.0) / 12.0)
	t -= float({"rain": 3.0, "windy": 1.0, "fog": 1.0}.get(kind, 0.0))
	return int(round(t))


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


func weather(now: float) -> Dictionary:
	var s := spell(now)
	var kind := weather_kind(s, int(d["seed"]), d["weather_kinds"])
	return {"kind": kind, "temp_c": temperature(hour(now), kind),
		"since": clock_text(s * float(d["weather_hours"]) * 3600.0)}


func time(now: float) -> Dictionary:
	var ws := world_seconds(now)
	var h := hour(now)
	return {"day": int(floor(ws / DAY)) + 1, "clock": clock_text(ws), "phase": phase(h),
		"light": light(h, weather(now)["kind"]), "world_seconds": int(ws), "scale": d["time_scale"]}


func sight(now: float) -> float:
	var kind: String = weather(now)["kind"]
	var far := float(d["sight_night"]) + (float(d["sight_day"]) - float(d["sight_night"])) * light(hour(now), kind)
	if kind == "fog":
		far *= 0.5
	return r1(far)


# ---------------------------------------------------------------------- the passing of time

func tick(now: float) -> void:
	_walk(now)
	var ws := world_seconds(now)
	var h := int(floor(ws / 3600.0))
	var p := phase(hour(now))
	var s := spell(now)
	if last_hour != null and h != last_hour:
		emit("hour", "", {"day": int(floor(ws / DAY)) + 1, "clock": clock_text(ws)})
	if last_phase != null and p != last_phase:
		emit("phase", PHASE_TEXT[p], {"phase": p, "clock": clock_text(ws)})
	if last_spell != null and s != last_spell:
		var w := weather(now)
		emit("weather", "the weather turned: %s" % w["kind"], w)
	last_hour = h
	last_phase = p
	last_spell = s


func _walk(now: float) -> void:
	if body["walk"] == null:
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
	return entry


# ---------------------------------------------------------------------- what she perceives

func observe(now: float, recent: Array = []) -> Dictionary:
	var here := place_of(body["at"])
	var holding = null
	if body["holding"] != null:
		var held: Dictionary = objects[body["holding"]]
		holding = {"id": held["id"], "name": held["name"]}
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
	return {"time": time(now), "weather": weather(now),
		"self": {"at": [r2(body["at"][0]), r2(body["at"][1])], "place": here["name"], "place_id": here["id"],
			"facing": body["facing"], "doing": doing, "holding": holding},
		"sight": sight(now), "near": near, "places": known, "actions": actions(now),
		"recent": recent.slice(maxi(0, recent.size() - 10))}


func actions(now: float) -> Array:
	var menu := [{"action": "look_around", "says": "look around"}]
	if body["walk"] != null:
		menu.append({"action": "stop", "says": "stop walking to %s" % body["walk"]["name"]})
		return menu
	var reach := float(d["reach"])
	var close := []
	var far := []
	for o in visible(now):
		if distance(where(o)) <= reach:
			close.append(o)
		else:
			far.append(o)
	if body["holding"] != null:
		var held: Dictionary = objects[body["holding"]]
		menu.append({"action": "place", "target": held["id"], "where": "here",
			"says": "put %s down here" % held["name"]})
		for o in close:
			if (o["container"] or o["surface"]) and o["id"] != held["id"] \
					and contents(o["id"]).size() < int(o["capacity"]):
				menu.append({"action": "place", "target": held["id"], "where": o["id"],
					"says": "put %s %s %s" % [held["name"], "in" if o["container"] else "on", o["name"]]})
		menu.append({"action": "look_at", "target": held["id"],
			"says": "look closely at %s in your hand" % held["name"]})
	else:
		for o in close.slice(0, OFFER_NEAR):
			if o["portable"]:
				menu.append({"action": "pick_up", "target": o["id"], "says": "pick up %s" % o["name"]})
	for o in close.slice(0, OFFER_NEAR):
		menu.append({"action": "look_at", "target": o["id"], "says": "look closely at %s" % o["name"]})
	var loose := far.filter(func(o): return o["in"] == null)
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
	for o in far.slice(0, OFFER_FAR):
		menu.append({"action": "look_at", "target": o["id"], "says": "look closely at %s" % o["name"]})
	return menu


# ---------------------------------------------------------------------- what she may do

func act(now: float, request: Dictionary) -> Dictionary:
	_walk(now)
	var action: String = request["action"]
	var target = request.get("target")
	var place = request.get("where")
	if action == "look_around":
		return {"done": true, "text": "you look around"}
	if action == "stop":
		if body["walk"] == null:
			return {"done": true, "text": "you are standing still"}
		var name: String = body["walk"]["name"]
		body["walk"] = null
		emit("stop", "you stopped on the way to %s" % name, {"at": [r2(body["at"][0]), r2(body["at"][1])]})
		return {"done": true, "text": "you stop on the way to %s" % name}
	if body["walk"] != null:
		return refuse("WALKING", "walking to %s; stop first or wait" % body["walk"]["name"])
	if action == "go_to":
		return _go_to(now, target)
	if action == "look_at":
		return _look_at(now, target)
	if action == "pick_up":
		return _pick_up(now, target)
	if action == "place":
		return _place(now, target, place)
	return refuse("UNKNOWN_ACTION", action)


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
	emit("pick_up", "you picked up %s" % o["name"], {"target": o["id"], "frm": was})
	return {"done": true, "text": "you pick up %s" % o["name"]}


func _place(now: float, target, place) -> Dictionary:
	if body["holding"] == null:
		return refuse("NOT_HOLDING", "your hands are empty")
	var held: Dictionary = objects[body["holding"]]
	if target != null and target != "" and target != held["id"]:
		return refuse("NOT_HOLDING", "you are holding %s, not that" % held["name"])
	if place == null or place == "" or place == "here":
		var ahead: Array = AHEAD.get(body["facing"], [0.0, 0.0])
		held["at"] = [body["at"][0] + ahead[0], body["at"][1] + ahead[1]]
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
