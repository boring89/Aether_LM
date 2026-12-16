extends RefCounted
## The world's socket, event log and saved state (M45). The protocol is src/aether/world/protocol.py:
## one JSON object per line, loopback only. One agent at a time; any number of spectators.

const Rules := preload("res://world.gd")

## Every logged event, for the scene (M51: her body's gestures).
signal happened(e: Dictionary)

const SERVER := "godot-world/6"
const PROTOCOL := 6
const MAX_LINE := 16384
const MAX_WAIT := 60.0
const OPS := ["hello", "observe", "act", "wait", "state", "subscribe", "bye"]
const ROLES := ["agent", "spectator"]
const ACTIONS := ["look_around", "go_to", "pick_up", "place", "look_at", "stop", "break", "make", "plant", "fill",
	"water", "throw", "balance", "practise", "set", "camera_place", "camera_switch", "camera_take", "sit", "lie_down",
	"get_up", "mirror", "look_choose", "look_set", "look_text", "look_back", "see"]
const MAX_TEXT := 200  # M52: her words for a name or pronouns, before the rules clean and shorten them
const BODY := ["move", "arrive", "stop", "pick_up", "place", "look_at", "break", "make", "plant", "fill", "water",
	"throw", "balance", "practise", "controller", "camera", "posture", "fall", "mirror", "look", "see"]
const SAVE_EVERY := 30.0
const RECENT := 200

var definition: Dictionary
var rules
var data_dir: String
var tcp := TCPServer.new()
var sessions: Array = []
var agent = null
var seq := 0
var events: Array = []
var saved_at := 0.0
var id_pattern := RegEx.new()
var body_kind := "line"
var motor = null  # M51: her ragdoll, when the body is in the physics


static func now() -> float:
	return Time.get_unix_time_from_system()


func _init(world_definition: Dictionary, dir: String, kind: String = "line") -> void:
	definition = world_definition
	body_kind = kind
	data_dir = dir
	id_pattern.compile("^[a-z0-9][a-z0-9-]{0,39}$")
	DirAccess.make_dir_recursive_absolute(data_dir)
	var state = null
	var path := data_dir.path_join("state.json")
	if FileAccess.file_exists(path):
		state = JSON.parse_string(FileAccess.get_file_as_string(path))
		if typeof(state) != TYPE_DICTIONARY or int(state.get("version", 0)) != int(definition["version"]):
			push_warning("state.json does not fit this world; starting anew (the old file is kept as state.old.json)")
			DirAccess.rename_absolute(path, data_dir.path_join("state.old.json"))
			state = null
		else:
			seq = int(state.get("seq", 0))
	# Times the rules are given are whole milliseconds, so the log can say them exactly and a replay on
	# another machine gets the same numbers (M50).
	var t := int(now() * 1000.0) / 1000.0
	if state != null:
		state["epoch"] = roundi(float(state["epoch"]) * 1000.0) / 1000.0
	rules = Rules.new(definition, t, state)
	rules.physical = body_kind == "ragdoll"
	var origin := {"epoch_ms": roundi(rules.epoch * 1000.0), "version": int(definition["version"]), "body": body_kind}
	rules.tick(t)  # what grew or fell while the server was down is logged after "start"
	if state == null:
		event("start", "the world server started", "world", {"server": SERVER, "away": null}.merged(origin))
	else:
		var away := t - float(state["saved"])
		event("start", "the world server came back; %.0f s passed meanwhile" % away, "world",
			{"server": SERVER, "away": snappedf(away, 0.1)}.merged(origin))
	flush()
	save()


func listen(port: int) -> int:
	return tcp.listen(port, "127.0.0.1")


# ---------------------------------------------------------------------- events and state

func event(kind: String, text: String = "", actor: String = "world", data: Dictionary = {}) -> void:
	var t := now()
	var ws: float = rules.world_seconds(t)
	seq += 1
	var e := {"seq": seq, "t": snappedf(t, 0.001), "day": int(floor(ws / 86400.0)) + 1,
		"clock": Rules.clock_text(ws), "kind": kind, "actor": actor, "text": text, "data": data}
	events.append(e)
	if events.size() > RECENT:
		events = events.slice(events.size() - RECENT)
	var date := Time.get_datetime_dict_from_unix_time(int(t))
	var path := data_dir.path_join("events-%04d%02d%02d.jsonl" % [date["year"], date["month"], date["day"]])
	var f: FileAccess
	if FileAccess.file_exists(path):
		f = FileAccess.open(path, FileAccess.READ_WRITE)
		if f != null:
			f.seek_end()
	else:
		f = FileAccess.open(path, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(e) + "\n")
		f.close()
	for s in sessions:
		if s["subscribed"]:
			send(s, {"event": e})
	happened.emit(e)


## M51: her pose, for drawing and films: one line per moment she moved, in its own file by day.
func record_pose(pose: Array) -> void:
	var t := now()
	var date := Time.get_datetime_dict_from_unix_time(int(t))
	var path := data_dir.path_join("poses-%04d%02d%02d.jsonl" % [date["year"], date["month"], date["day"]])
	var f: FileAccess
	if FileAccess.file_exists(path):
		f = FileAccess.open(path, FileAccess.READ_WRITE)
		if f != null:
			f.seek_end()
	else:
		f = FileAccess.open(path, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify({"t_ms": int(t * 1000.0), "pose": pose}) + "\n")
		f.close()


func flush() -> void:
	for e in rules.drain():
		event(e["kind"], e["text"], "aether" if e["kind"] in BODY else "world", e["data"])


func tick() -> void:
	rules.tick(now())
	flush()


func save() -> void:
	var state: Dictionary = rules.state()
	saved_at = now()
	state["saved"] = saved_at
	state["seq"] = seq
	state["version"] = definition["version"]
	var tmp := data_dir.path_join("state.json.tmp")
	var f := FileAccess.open(tmp, FileAccess.WRITE)
	if f == null:
		push_error("cannot write %s" % tmp)
		return
	f.store_string(JSON.stringify(state))
	f.close()
	DirAccess.rename_absolute(tmp, data_dir.path_join("state.json"))


func recent(n: int = 8) -> Array:
	var lines := []
	for e in events:
		if e["text"] != "" and e["kind"] != "start":
			lines.append("%s %s" % [e["clock"], e["text"]])
	return lines.slice(maxi(0, lines.size() - n))


func shutdown() -> void:
	tick()
	event("shutdown", "the world server stopped")
	save()
	for s in sessions:
		s["peer"].disconnect_from_host()
	tcp.stop()


# ---------------------------------------------------------------------- the socket

func poll() -> void:
	tick()
	while tcp.is_connection_available():
		var peer := tcp.take_connection()
		peer.set_no_delay(true)
		sessions.append({"peer": peer, "buf": PackedByteArray(), "role": "", "name": "", "wait": null,
			"subscribed": false, "open": true})
	for s in sessions:
		_read(s)
		_check_wait(s)
	for s in sessions.filter(func(x): return not x["open"]):
		_close(s)
	sessions = sessions.filter(func(x): return x["open"])
	if now() - saved_at >= SAVE_EVERY:
		save()


func _read(s: Dictionary) -> void:
	var peer: StreamPeerTCP = s["peer"]
	peer.poll()
	if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
		s["open"] = false
		return
	var available := peer.get_available_bytes()
	if available > 0:
		var got := peer.get_data(available)
		if got[0] != OK:
			s["open"] = false
			return
		s["buf"].append_array(got[1])
	while s["open"]:
		var buf: PackedByteArray = s["buf"]
		var end := buf.find(10)
		if end < 0:
			if buf.size() > MAX_LINE:
				send(s, {"id": null, "ok": false, "error": "BAD_REQUEST", "message": "line too long"})
				s["open"] = false
			return
		var line := buf.slice(0, end)
		s["buf"] = buf.slice(end + 1)
		if s["wait"] != null:
			# one request at a time: a line sent while a wait is pending ends that wait first
			_finish_wait(s)
		var message = null
		if line.size() <= MAX_LINE:
			var parser := JSON.new()  # parse_string would log an engine error for every bad line
			if parser.parse(line.get_string_from_utf8()) == OK:
				message = parser.data
		if typeof(message) != TYPE_DICTIONARY:
			send(s, {"id": null, "ok": false, "error": "BAD_REQUEST", "message": "not a JSON object"})
			continue
		var reply = _handle(s, message)
		if reply == null:
			continue  # a wait: answered later
		reply["id"] = message.get("id")
		if not reply.has("ok"):
			reply["ok"] = not reply.has("error")
		send(s, reply)
		if message.get("op") == "bye":
			s["open"] = false


func send(s: Dictionary, message: Dictionary) -> void:
	var peer: StreamPeerTCP = s["peer"]
	if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
		s["open"] = false
		return
	if peer.put_data((JSON.stringify(message) + "\n").to_utf8_buffer()) != OK:
		s["open"] = false


func _close(s: Dictionary) -> void:
	s["subscribed"] = false
	s["peer"].disconnect_from_host()
	if is_same(agent, s):
		agent = null
		tick()
		event("leave", "%s left the world" % s["name"], "aether")
		save()


# ---------------------------------------------------------------------- requests

func _handle(s: Dictionary, m: Dictionary):
	var op = m.get("op")
	if typeof(op) != TYPE_STRING or not (op in OPS):
		return Rules.refuse("UNKNOWN_OP", str(op).left(40))
	if op == "hello":
		var role = m.get("role")
		if typeof(role) != TYPE_STRING or not (role in ROLES):
			return Rules.refuse("BAD_REQUEST", "role")
		if role == "agent":
			if agent != null and not is_same(agent, s):
				return Rules.refuse("BUSY", "someone is already in the body")
			agent = s
			var name = m.get("name")
			s["name"] = "aether" if typeof(name) != TYPE_STRING or name == "" else name.left(40)
			tick()
			event("enter", "%s came into the world" % s["name"], "aether")
		s["role"] = role
		return {"server": SERVER, "protocol": PROTOCOL, "world": definition["name"],
			"time_scale": definition["time_scale"], "engine": Engine.get_version_info()["string"]}
	if s["role"] == "":
		return Rules.refuse("NO_HELLO", "say hello first")
	if op == "bye":
		return {}
	if op == "state":
		var t := now()
		var reply := {"state": rules.state(), "time": rules.time(t), "weather": rules.weather(t), "seq": seq,
			"agent": null if agent == null else agent["name"], "body": body_kind}
		if motor != null:
			reply["pose"] = motor.pose()
		return reply
	if op == "subscribe":
		s["subscribed"] = true
		return {"seq": seq}
	if s["role"] != "agent":
		return Rules.refuse("NOT_ALLOWED", "spectators only watch")
	if op == "observe":
		return {"observation": rules.observe(now(), recent())}
	if op == "act":
		var request := {"action": m.get("action")}
		if typeof(request["action"]) != TYPE_STRING or not (request["action"] in ACTIONS):
			return Rules.refuse("UNKNOWN_ACTION", str(request["action"]).left(40))
		for key in ["target", "where"]:
			var value = m.get(key)
			if value == null or (typeof(value) == TYPE_STRING and value == ""):
				continue
			if typeof(value) != TYPE_STRING or id_pattern.search(value) == null:
				return Rules.refuse("NO_TARGET", "bad %s" % key)
			request[key] = value
		var words = m.get("text")
		if words != null:  # her words, for "look_text" (M52)
			if typeof(words) != TYPE_STRING or words.length() > MAX_TEXT:
				return Rules.refuse("BAD_REQUEST", "text")
			request["text"] = words
		var numbers = m.get("params")
		if numbers != null:  # a controller's numbers, for "set"
			if typeof(numbers) != TYPE_DICTIONARY or numbers.size() > 8:
				return Rules.refuse("BAD_REQUEST", "params")
			request["params"] = {}
			for key in numbers:
				var value = numbers[key]
				if typeof(key) != TYPE_STRING or id_pattern.search(key) == null \
						or not (typeof(value) in [TYPE_INT, TYPE_FLOAT]) or is_nan(value) or absf(value) > 1e6:
					return Rules.refuse("BAD_REQUEST", "params")
				request["params"][key] = float(value)
		var ms := int(now() * 1000.0) + 1  # never before a tick that already happened
		var body_at: Array = [snappedf(rules.body["at"][0], 0.001), snappedf(rules.body["at"][1], 0.001)]
		if rules.physical:  # the replay puts her where the physics had her (M51)
			rules.body["at"] = body_at.duplicate()
		var result: Dictionary = rules.act(ms / 1000.0, request)
		if result.has("error"):
			event("refused", "", "aether", {"action": request, "error": result["error"]})
			return result
		flush()
		var record := {"action": request, "now_ms": ms}  # all a replay needs (M50)
		if rules.physical:
			record["body_at"] = body_at
		event("act", "", "record", record)
		save()
		return {"result": result, "observation": rules.observe(now(), recent())}
	# wait: answered from poll() when the body is idle again or the seconds are up
	var seconds = m.get("seconds", 5)
	if not (typeof(seconds) in [TYPE_INT, TYPE_FLOAT]) or seconds < 0 or seconds > MAX_WAIT:
		return Rules.refuse("BAD_REQUEST", "seconds")
	var t0 := now()
	s["wait"] = {"id": m.get("id"), "start": t0, "end": t0 + float(seconds), "walking": rules.body["walk"] != null}
	return null


func _check_wait(s: Dictionary) -> void:
	if s["wait"] == null or not s["open"]:
		return
	var w: Dictionary = s["wait"]
	if now() >= w["end"] or (w["walking"] and rules.body["walk"] == null):
		_finish_wait(s)


func _finish_wait(s: Dictionary) -> void:
	var w: Dictionary = s["wait"]
	s["wait"] = null
	save()
	send(s, {"id": w["id"], "ok": true, "waited": snappedf(now() - w["start"], 0.01),
		"observation": rules.observe(now(), recent())})
