extends Node3D
## The spectator (M47): a window onto Aether's world, for the user. It only watches.
##
## It connects to the world as a spectator, asks for the whole state twice a second and gets every event
## pushed, and draws what the state says: the land, the things, her, the sun, the weather, the season.
## It never acts and has no way to: the server refuses a spectator's `act`.
##
##   godot --path godot/spectator -- --port 7473 --world ../world/world.json [--shot out.png --shot-after 4]
##
## Mouse: drag to turn, wheel to zoom. F: follow her / the whole meadow. Esc: quit.

const POLL := 0.5
const RETRY := 3.0
const ZH_SEASON := {"spring": "春", "summer": "夏", "autumn": "秋", "winter": "冬"}
const ZH_PHASE := {"night": "夜", "dawn": "黎明", "day": "白天", "dusk": "黃昏"}
const ZH_WEATHER := {"clear": "晴", "cloudy": "多雲", "rain": "雨", "fog": "霧", "windy": "風", "snow": "雪"}

var host := "127.0.0.1"
var port := 7473
var definition: Dictionary = {}
var models: Dictionary = {}
var assets_dir := ""
var shot_path := ""
var shot_after := 4.0
var view := "overview"

var peer := StreamPeerTCP.new()
var buffer := PackedByteArray()
var connected := false
var greeted := false
var next_try := 0.0
var next_poll := 0.0
var next_id := 1
var age := 0.0

var world_state: Dictionary = {}
var time_info: Dictionary = {}
var weather_info: Dictionary = {}
var agent = null
var events: Array = []

var cache := {}
var things := {}       # id -> {node, key}
var body_node: Node3D
var body_anim: AnimationPlayer
## M51: her ragdoll's parts, in the order of godot/world/ragdoll.gd's NAMES, with the same shapes.
const RAGDOLL := [["box", [0.30, 0.16, 0.18]], ["box", [0.26, 0.18, 0.16]], ["box", [0.32, 0.22, 0.18]],
	["sphere", [0.10]], ["capsule", [0.045, 0.30]], ["capsule", [0.04, 0.26]], ["box", [0.04, 0.16, 0.08]],
	["capsule", [0.045, 0.30]], ["capsule", [0.04, 0.26]], ["box", [0.04, 0.16, 0.08]],
	["capsule", [0.065, 0.42]], ["capsule", [0.05, 0.40]], ["box", [0.09, 0.06, 0.24]],
	["capsule", [0.065, 0.42]], ["capsule", [0.05, 0.40]], ["box", [0.09, 0.06, 0.24]]]
var body_pose: Array = []
var ragdoll_parts: Array = []
var body_target := Vector3.ZERO
var body_moving := false
var ground: MeshInstance3D
var sun: DirectionalLight3D
var environment: Environment
var seasonal: Array = []   # [node, seasons shown in]
var rain: CPUParticles3D
var camera: Camera3D
var yaw := 0.6
var pitch := 0.75
var distance := 48.0
var follow := false
var focus := Vector3.ZERO
var dragging := false
var hud: Label
var ticker: Label
var shown_season := ""
var signs: Array = []
var cam_nodes := {}        # her cameras, drawn as small boxes on poles
var film_path := ""
var film_out := ""
var film: Array = []
var film_at := 0
var film_wait := 0
var pose = null            # the camera we look through, when not the free one


func _ready() -> void:
	var args := OS.get_cmdline_user_args()
	var world_path := ""
	var i := 0
	while i < args.size():
		var value := args[i + 1] if i + 1 < args.size() else ""
		match args[i]:
			"--host":
				host = value
			"--port":
				port = int(value)
			"--world":
				world_path = value
			"--shot":
				shot_path = value
			"--shot-after":
				shot_after = float(value)
			"--view":
				view = value
			"--film":
				film_path = value
			"--out":
				film_out = value
		i += 2
	if world_path == "":
		world_path = ProjectSettings.globalize_path("res://").path_join("../world/world.json")
	definition = JSON.parse_string(FileAccess.get_file_as_string(world_path))
	models = JSON.parse_string(FileAccess.get_file_as_string("res://models.json"))
	assets_dir = ProjectSettings.globalize_path("res://assets")
	follow = view == "follow"
	if follow:
		distance = 6.0
		pitch = 0.45
	_build()
	if film_path != "":
		for line in FileAccess.get_file_as_string(film_path).split("\n", false):
			film.append(JSON.parse_string(line))
		hud.visible = false
		ticker.visible = false
		for sign in signs:
			sign.visible = false


# ---------------------------------------------------------------------- the connection

func _send(message: Dictionary) -> void:
	message["id"] = next_id
	next_id += 1
	peer.put_data((JSON.stringify(message) + "\n").to_utf8_buffer())


func _network(delta: float) -> void:
	age += delta
	peer.poll()
	var status := peer.get_status()
	if status == StreamPeerTCP.STATUS_NONE or status == StreamPeerTCP.STATUS_ERROR:
		connected = false
		greeted = false
		if age >= next_try:
			next_try = age + RETRY
			peer = StreamPeerTCP.new()
			buffer = PackedByteArray()
			peer.connect_to_host(host, port)
		return
	if status != StreamPeerTCP.STATUS_CONNECTED:
		return
	if not greeted:
		greeted = true
		_send({"op": "hello", "role": "spectator", "name": "spectator"})
		_send({"op": "subscribe"})
		next_poll = age
	if age >= next_poll:
		next_poll = age + (POLL if body_pose.is_empty() else 0.15)  # a ragdoll moves too much for two a second
		_send({"op": "state"})
	var available := peer.get_available_bytes()
	if available > 0:
		var got := peer.get_data(available)
		if got[0] == OK:
			buffer.append_array(got[1])
	while true:
		var end := buffer.find(10)
		if end < 0:
			break
		var line := buffer.slice(0, end).get_string_from_utf8()
		buffer = buffer.slice(end + 1)
		var parser := JSON.new()
		if parser.parse(line) != OK or typeof(parser.data) != TYPE_DICTIONARY:
			continue
		var message: Dictionary = parser.data
		if message.has("event"):
			var e: Dictionary = message["event"]
			if str(e.get("text", "")) != "":
				events.append("%s  %s" % [e["clock"], e["text"]])
				if events.size() > 8:
					events = events.slice(events.size() - 8)
		elif message.has("state"):
			connected = true
			world_state = message["state"]
			time_info = message["time"]
			weather_info = message["weather"]
			agent = message.get("agent")
			body_pose = message.get("pose", [])


# ---------------------------------------------------------------------- models

func _load(file: String) -> Node3D:
	if not cache.has(file):
		var document := GLTFDocument.new()
		var gltf := GLTFState.new()
		var scene: Node3D = null
		if document.append_from_file(assets_dir.path_join(file), gltf) == OK:
			scene = document.generate_scene(gltf)
		cache[file] = scene
	if cache[file] == null:
		return null
	return cache[file].duplicate()


func _bounds(node: Node, xform: Transform3D, box: Array) -> void:
	if node is Node3D:
		xform = xform * (node as Node3D).transform
	if node is MeshInstance3D and (node as MeshInstance3D).mesh != null:
		var aabb: AABB = xform * (node as MeshInstance3D).mesh.get_aabb()
		box[0] = aabb if box[0] == null else (box[0] as AABB).merge(aabb)
	for child in node.get_children():
		_bounds(child, xform, box)


## A model scaled to `height` metres, standing on the ground at its holder's origin.
func _fitted(file: String, height: float) -> Node3D:
	var holder := Node3D.new()
	var model := _load(file)
	if model == null:
		return holder
	var box := [null]
	_bounds(model, Transform3D.IDENTITY, box)
	if box[0] != null and (box[0] as AABB).size.y > 0.0001:
		var aabb: AABB = box[0]
		var k := height / aabb.size.y
		model.scale = model.scale * k
		var centre := aabb.get_center()
		model.position = Vector3(-centre.x * k, -aabb.position.y * k, -centre.z * k)
	holder.add_child(model)
	return holder


func _primitive(kind: String) -> Node3D:
	var node := MeshInstance3D.new()
	var mesh := SphereMesh.new()
	var size := 0.16
	if kind == "seed":
		size = 0.06
	mesh.radius = size / 2.0
	mesh.height = size
	if kind == "feather" or kind == "quill":
		mesh.height = 0.04
		mesh.radius = 0.12
	node.mesh = mesh
	node.position.y = size / 2.0
	var material := StandardMaterial3D.new()
	var c: Array = models["colours"].get(kind, [0.6, 0.6, 0.6])
	material.albedo_color = Color(c[0], c[1], c[2])
	if kind == "lantern":
		material.emission_enabled = true
		material.emission = material.albedo_color
	node.material_override = material
	var holder := Node3D.new()
	holder.add_child(node)
	return holder


func _spec_for(o: Dictionary, season: String) -> Dictionary:
	var spec = null
	if o["plant"] != null:
		var species: Dictionary = definition["plants"][o["plant"]["species"]]
		var stage := 0
		for i in species["stages"].size():
			if float(o["plant"]["growth"]) >= float(species["stages"][i][0]):
				stage = i
		spec = models["plant_stages"][mini(stage, models["plant_stages"].size() - 1)]
	elif models["named"].has(o["id"]):
		spec = models["named"][o["id"]]
	elif models["kinds"].has(o["kind"]):
		spec = models["kinds"][o["kind"]]
	if spec == null:
		return {}
	return {"file": spec.get(season, spec["file"]), "height": float(spec["height"])}


# ---------------------------------------------------------------------- the land

func height(x: float, z: float) -> float:
	var h := 0.0
	for hill in definition["hills"]:
		var k := Vector2(x - hill["at"][0], z - hill["at"][1]).length() / float(hill["radius"])
		if k < 1.0:
			h += float(hill["height"]) * pow(1.0 - k * k, 2.0)
	var pond: Dictionary = definition["pond"]
	var k2 := Vector2(x - pond["at"][0], z - pond["at"][1]).length() / float(pond["radius"])
	if k2 < 1.0:
		h -= float(pond["depth"]) * (1.0 - k2 * k2)
	return h


func _on_ground(x: float, z: float) -> Vector3:
	return Vector3(x, height(x, z), z)


func _scatter(files: Array, count: int, tall: float, seasons: Array, rng: RandomNumberGenerator) -> void:
	var half := float(definition["size"]) / 2.0 - 2.0
	var pond: Dictionary = definition["pond"]
	for n in count:
		var x := rng.randf_range(-half, half)
		var z := rng.randf_range(-half, half)
		if Vector2(x - pond["at"][0], z - pond["at"][1]).length() < float(pond["radius"]) + 0.5:
			continue
		var node := _fitted(files[rng.randi() % files.size()], tall * rng.randf_range(0.7, 1.3))
		node.position = _on_ground(x, z)
		node.rotation.y = rng.randf() * TAU
		add_child(node)
		if not seasons.is_empty():
			seasonal.append([node, seasons])


func _build() -> void:
	var size := int(definition["size"])
	var half := size / 2.0
	var st := SurfaceTool.new()
	st.begin(Mesh.PRIMITIVE_TRIANGLES)
	for ix in size:
		for iz in size:
			var x0 := ix - half
			var z0 := iz - half
			var corners := [Vector2(x0, z0), Vector2(x0 + 1, z0), Vector2(x0 + 1, z0 + 1), Vector2(x0, z0 + 1)]
			for index in [0, 1, 2, 0, 2, 3]:
				var c: Vector2 = corners[index]
				st.add_vertex(_on_ground(c.x, c.y))
	st.generate_normals()
	ground = MeshInstance3D.new()
	ground.mesh = st.commit()
	ground.material_override = StandardMaterial3D.new()
	add_child(ground)

	var pond: Dictionary = definition["pond"]
	var water := MeshInstance3D.new()
	var disc := CylinderMesh.new()
	disc.top_radius = float(pond["radius"]) * 0.82
	disc.bottom_radius = disc.top_radius
	disc.height = 0.05
	water.mesh = disc
	var blue := StandardMaterial3D.new()
	blue.albedo_color = Color(0.2, 0.45, 0.75, 0.85)
	blue.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	blue.roughness = 0.1
	water.material_override = blue
	water.position = Vector3(pond["at"][0], -0.32, pond["at"][1])
	add_child(water)

	# scenery: only to look at; none of it is in the world's rules
	var rng := RandomNumberGenerator.new()
	rng.seed = int(definition["seed"])
	var scenery: Dictionary = models["scenery"]
	_scatter(scenery["grass"], 260, 0.3, [], rng)
	_scatter(scenery["flowers"], 90, 0.3, ["spring", "summer"], rng)
	_scatter(scenery["mushrooms"], 40, 0.2, ["autumn"], rng)
	for n in 5:
		var lily := _fitted(scenery["lilies"][n % 2], 0.06)
		var a := rng.randf() * TAU
		var r := rng.randf_range(0.5, float(pond["radius"]) * 0.7)
		lily.position = Vector3(pond["at"][0] + cos(a) * r, -0.28, pond["at"][1] + sin(a) * r)
		lily.scale = Vector3(2.5, 1, 2.5)
		add_child(lily)
		seasonal.append([lily, ["spring", "summer", "autumn"]])
	for place in definition["places"]:
		var sign := Label3D.new()
		sign.text = place["name"]
		sign.billboard = BaseMaterial3D.BILLBOARD_ENABLED
		sign.fixed_size = true
		sign.pixel_size = 0.0011
		sign.no_depth_test = true
		sign.modulate = Color(1, 1, 1, 0.8)
		sign.outline_size = 8
		sign.position = _on_ground(place["at"][0], place["at"][1]) + Vector3(0, 3.2, 0)
		add_child(sign)
		signs.append(sign)
		if place["id"] == "cabin":
			var tent := _fitted(scenery["cabin"]["file"], float(scenery["cabin"]["height"]))
			tent.position = _on_ground(place["at"][0] - 2.5, place["at"][1] - 1.5)
			tent.rotation.y = 0.8
			add_child(tent)
		elif place["id"] == "stones":
			for n in 7:
				var a := TAU * n / 7.0 + 0.4
				var stone := _fitted(scenery["circle"][n % 2], rng.randf_range(1.2, 1.9))
				stone.position = _on_ground(place["at"][0] + cos(a) * 4.0, place["at"][1] + sin(a) * 4.0)
				stone.rotation.y = rng.randf() * TAU
				add_child(stone)

	# a skinned model's meshes say nothing true about its height, so she is scaled by a number, not fitted
	body_node = Node3D.new()
	var figure := _load(models["body"]["file"])
	if figure != null:
		figure.scale = Vector3.ONE * float(models["body"]["scale"])
		body_node.add_child(figure)
	body_node.visible = false
	add_child(body_node)
	var skin := StandardMaterial3D.new()
	skin.albedo_color = Color(0.93, 0.86, 0.95)
	for spec in RAGDOLL:
		var part := MeshInstance3D.new()
		match spec[0]:
			"box":
				var m := BoxMesh.new()
				m.size = Vector3(spec[1][0], spec[1][1], spec[1][2])
				part.mesh = m
			"sphere":
				var m := SphereMesh.new()
				m.radius = spec[1][0]
				m.height = spec[1][0] * 2.0
				part.mesh = m
			_:
				var m := CapsuleMesh.new()
				m.radius = spec[1][0]
				m.height = spec[1][1]
				part.mesh = m
		part.material_override = skin
		part.visible = false
		add_child(part)
		ragdoll_parts.append(part)
	body_anim = body_node.find_child("AnimationPlayer", true, false) as AnimationPlayer
	if body_anim != null:
		for name in ["idle", "walk"]:
			if body_anim.has_animation(name):
				body_anim.get_animation(name).loop_mode = Animation.LOOP_LINEAR

	sun = DirectionalLight3D.new()
	sun.shadow_enabled = true
	add_child(sun)
	var sky := Sky.new()
	var sky_material := ProceduralSkyMaterial.new()
	sky_material.ground_bottom_color = Color(0.32, 0.4, 0.34)
	sky_material.ground_horizon_color = Color(0.62, 0.7, 0.74)
	sky.sky_material = sky_material
	environment = Environment.new()
	environment.background_mode = Environment.BG_SKY
	environment.sky = sky
	environment.ambient_light_source = Environment.AMBIENT_SOURCE_SKY
	environment.tonemap_mode = Environment.TONE_MAPPER_FILMIC
	environment.fog_enabled = true
	environment.fog_density = 0.0
	var world_environment := WorldEnvironment.new()
	world_environment.environment = environment
	add_child(world_environment)

	rain = CPUParticles3D.new()
	rain.emitting = false
	rain.amount = 900
	rain.lifetime = 1.6
	rain.emission_shape = CPUParticles3D.EMISSION_SHAPE_BOX
	rain.emission_box_extents = Vector3(22, 0.5, 22)
	rain.direction = Vector3.DOWN
	rain.spread = 2.0
	rain.gravity = Vector3(0, -30, 0)
	var drop := BoxMesh.new()
	drop.size = Vector3(0.03, 0.35, 0.03)
	rain.mesh = drop
	var drop_material := StandardMaterial3D.new()
	drop_material.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	drop_material.albedo_color = Color(0.8, 0.85, 1.0)
	rain.material_override = drop_material
	add_child(rain)

	camera = Camera3D.new()
	camera.far = 400.0
	add_child(camera)

	var layer := CanvasLayer.new()
	add_child(layer)
	var font := SystemFont.new()
	font.font_names = PackedStringArray(["PingFang TC", "Heiti TC", "Noto Sans CJK TC", "sans-serif"])
	hud = _label(font, 22)
	hud.position = Vector2(18, 14)
	layer.add_child(hud)
	ticker = _label(font, 16)
	layer.add_child(ticker)
	_place_camera()


func _label(font: Font, size: int) -> Label:
	var label := Label.new()
	label.add_theme_font_override("font", font)
	label.add_theme_font_size_override("font_size", size)
	label.add_theme_color_override("font_color", Color.WHITE)
	label.add_theme_color_override("font_outline_color", Color(0, 0, 0, 0.85))
	label.add_theme_constant_override("outline_size", 6)
	return label


# ---------------------------------------------------------------------- each frame

## A film: one picture per frame of the file, drawn from the state in it, through the camera in it.
func _film() -> void:
	if film_at >= film.size():
		print("spectator: filmed %d frames into %s" % [film.size(), film_out])
		get_tree().quit()
		return
	if film_wait == 0:
		var frame: Dictionary = film[film_at]
		world_state = frame["state"]
		time_info = frame["time"]
		weather_info = frame["weather"]
		agent = frame.get("agent")
		body_pose = frame.get("pose", [])
		pose = frame["camera"]
		_sync(1.0)
		_place_camera()
	film_wait += 1
	if film_wait >= 3:  # drawn: keep it
		get_viewport().get_texture().get_image().save_png(film_out.path_join("frame-%05d.png" % film_at))
		film_at += 1
		film_wait = 0


func _process(delta: float) -> void:
	if film_path != "":
		_film()
		return
	_network(delta)
	if not world_state.is_empty():
		_sync(delta)
	_hud()
	_place_camera()
	if shot_path != "" and age >= shot_after:
		var image := get_viewport().get_texture().get_image()
		image.save_png(shot_path)
		print("spectator: saved %s (connected: %s, things: %d, body animation: %s)" % [
			shot_path, connected, things.size(), body_anim.current_animation if body_anim != null else "none"])
		get_tree().quit()


func _where(o: Dictionary) -> Array:
	if o["held"]:
		return world_state["body"]["at"]
	if o["in"] != null and world_state["objects"].has(o["in"]):
		return _where(world_state["objects"][o["in"]])
	return o["at"]


func _sync(delta: float) -> void:
	var season: String = time_info.get("season", "spring")
	var objects: Dictionary = world_state["objects"]
	for id in things.keys():
		if not objects.has(id):
			things[id]["node"].queue_free()
			things.erase(id)
	var on_top := {}
	for id in objects:
		var o: Dictionary = objects[id]
		var spec := _spec_for(o, season)
		var key := "%s|%s" % [spec.get("file", o["kind"]), spec.get("height", 0)]
		if things.has(id) and things[id]["key"] != key:  # it grew, or the season turned
			things[id]["node"].queue_free()
			things.erase(id)
		if not things.has(id):
			var node: Node3D = _primitive(o["kind"]) if spec.is_empty() else _fitted(spec["file"], spec["height"])
			node.rotation.y = float(hash(id) % 628) / 100.0
			add_child(node)
			things[id] = {"node": node, "key": key, "placed": false}
		var at: Array = _where(o)
		var target := _on_ground(at[0], at[1])
		if o["held"] and not body_pose.is_empty():
			var hand: Node3D = ragdoll_parts[6]
			target = hand.global_transform * Vector3(0, -0.1, -0.03)
		elif o["held"]:
			var forward := body_node.global_transform.basis.z
			target = body_node.position + Vector3(0, 0.75, 0) + forward * 0.35
		elif o["in"] != null and objects.has(o["in"]):
			var slot: int = on_top.get(o["in"], 0)
			on_top[o["in"]] = slot + 1
			var holder_spec := _spec_for(objects[o["in"]], season)
			target += Vector3(0.22 * (slot - 0.5), float(holder_spec.get("height", 0.3)) * 0.95, 0.0)
		var entry: Dictionary = things[id]
		if not entry["placed"]:
			entry["node"].position = target
			entry["placed"] = true
		else:
			entry["node"].position = entry["node"].position.lerp(target, minf(1.0, delta * 10.0))

	# her
	var ragdoll := body_pose.size() == ragdoll_parts.size()
	for i in ragdoll_parts.size():
		ragdoll_parts[i].visible = ragdoll
		if ragdoll:
			var p: Array = body_pose[i]
			var want := Transform3D(Basis(Quaternion(p[3], p[4], p[5], p[6]).normalized()), Vector3(p[0], p[1], p[2]))
			ragdoll_parts[i].transform = want if film_path != "" else ragdoll_parts[i].transform.interpolate_with(want, minf(1.0, delta * 12.0))
	if ragdoll:  # the old figure stays as the place the views follow, unseen
		body_node.visible = false
		body_node.position = Vector3(body_pose[0][0], body_pose[0][1] - 0.95, body_pose[0][2])
		_cameras()
	else:
		body_node.visible = true  # her body stays where she left it, whether she is in it or not
		var b: Array = world_state["body"]["at"]
		body_target = _on_ground(b[0], b[1])
		var walk = world_state["body"]["walk"]
		if walk != null and film_path == "":  # between two states she keeps walking, as the world moves her
			var to := Vector2(walk["to"][0], walk["to"][1])
			var here := Vector2(body_node.position.x, body_node.position.z)
			var step := float(definition["walk_speed"]) * delta
			if here.distance_to(to) > step:
				here = here.move_toward(to, step)
				if here.distance_to(Vector2(b[0], b[1])) < 1.5:  # never far from what the world last said
					body_target = _on_ground(here.x, here.y)
		# only for the eye: "at the pond" is its middle in the rules; she is drawn on the shore
		var pond: Dictionary = definition["pond"]
		var from_pond := Vector2(body_target.x - pond["at"][0], body_target.z - pond["at"][1])
		if from_pond.length() < float(pond["radius"]):
			var shore := from_pond.normalized() if from_pond.length() > 0.05 else Vector2(0.8, 0.6)
			body_target = _on_ground(pond["at"][0] + shore.x * float(pond["radius"]), pond["at"][1] + shore.y * float(pond["radius"]))
		if walk == null:  # and beside a trunk, not inside it
			for id in objects:
				var o: Dictionary = objects[id]
				if o["kind"] != "tree" or o["held"]:
					continue
				var away := Vector2(body_target.x - o["at"][0], body_target.z - o["at"][1])
				if away.length() < 0.9:
					var out := away.normalized() if away.length() > 0.05 else Vector2(0.6, 0.8)
					body_target = _on_ground(o["at"][0] + out.x * 0.9, o["at"][1] + out.y * 0.9)
		var before := body_node.position
		body_node.position = body_node.position.lerp(body_target, minf(1.0, delta * 8.0)) if walk == null else body_target
		_cameras()
		if before.distance_to(body_target) > 20.0:
			body_node.position = body_target
		var moved := Vector2(body_node.position.x - before.x, body_node.position.z - before.z)
		body_moving = walk != null
		if moved.length() > 0.001:
			body_node.rotation.y = lerp_angle(body_node.rotation.y, atan2(moved.x, moved.y), minf(1.0, delta * 8.0))
		if body_anim != null:
			var wanted := "walk" if body_moving else "idle"
			if body_anim.current_animation != wanted and body_anim.has_animation(wanted):
				body_anim.play(wanted, 0.2)

	# the sky, the weather, the season
	var seasons: Array = definition["seasons"]
	var s: Dictionary = seasons[0]
	for candidate in seasons:
		if candidate["name"] == season:
			s = candidate
	var hour := float(int(time_info.get("world_seconds", 0)) % 86400) / 3600.0
	var along := (hour - float(s["rise"])) / (float(s["set"]) - float(s["rise"]))
	sun.rotation = Vector3(-PI * clampf(along, -0.15, 1.15), 0.5, 0.0)
	var light := float(time_info.get("light", 1.0))
	sun.light_energy = light * 1.2
	sun.light_color = Color(1.0, 0.75 + 0.25 * light, 0.6 + 0.4 * light)
	environment.ambient_light_energy = 0.15 + 0.85 * light
	environment.background_energy_multiplier = 0.08 + 0.92 * light
	var kind: String = weather_info.get("kind", "clear")
	var fog := 0.0
	if kind == "fog":
		fog = 0.045
	elif kind == "snow":
		fog = 0.02
	elif kind == "rain":
		fog = 0.008
	environment.fog_density = lerpf(environment.fog_density, fog, minf(1.0, delta * 2.0))
	environment.fog_light_color = Color(0.75, 0.78, 0.82) * (0.2 + 0.8 * light)
	rain.emitting = kind == "rain" or kind == "snow"
	rain.gravity = Vector3(0, -30, 0) if kind == "rain" else Vector3(0.6, -2.5, 0)
	rain.lifetime = 1.6 if kind == "rain" else 9.0
	(rain.mesh as BoxMesh).size = Vector3(0.03, 0.35, 0.03) if kind == "rain" else Vector3(0.07, 0.07, 0.07)
	rain.position = focus + Vector3(0, 18, 0)
	if season != shown_season:
		shown_season = season
		var c: Array = models["ground"][season]
		(ground.material_override as StandardMaterial3D).albedo_color = Color(c[0], c[1], c[2])
		for entry in seasonal:
			entry[0].visible = season in entry[1]


## Her cameras as things in the meadow, and which one we look through.
func _cameras() -> void:
	var own: Dictionary = world_state.get("cameras", {})
	for id in cam_nodes.keys():
		if not own.has(id):
			cam_nodes[id]["node"].queue_free()
			cam_nodes.erase(id)
	for id in own:
		var c: Dictionary = own[id]
		if not cam_nodes.has(id):
			var node := Node3D.new()
			var pole := MeshInstance3D.new()
			var stick := CylinderMesh.new()
			stick.top_radius = 0.02
			stick.bottom_radius = 0.03
			stick.height = float(c["height"]) - 0.15
			pole.mesh = stick
			pole.position.y = stick.height / 2.0
			node.add_child(pole)
			var box := MeshInstance3D.new()
			var cube := BoxMesh.new()
			cube.size = Vector3(0.16, 0.12, 0.22)
			box.mesh = cube
			box.position.y = stick.height + 0.06
			var dark := StandardMaterial3D.new()
			dark.albedo_color = Color(0.12, 0.12, 0.14)
			box.material_override = dark
			pole.material_override = dark
			node.add_child(box)
			var lamp := MeshInstance3D.new()
			var dot := SphereMesh.new()
			dot.radius = 0.03
			dot.height = 0.06
			lamp.mesh = dot
			lamp.position = Vector3(0.05, stick.height + 0.14, 0.0)
			lamp.material_override = StandardMaterial3D.new()
			node.add_child(lamp)
			node.position = _on_ground(c["at"][0], c["at"][1])
			node.rotation.y = -deg_to_rad(float(c["yaw"]))
			add_child(node)
			cam_nodes[id] = {"node": node, "lamp": lamp}
		var red: StandardMaterial3D = cam_nodes[id]["lamp"].material_override
		red.albedo_color = Color(0.9, 0.1, 0.1) if c["on"] else Color(0.25, 0.25, 0.25)
		red.emission_enabled = c["on"]
		red.emission = Color(1.0, 0.1, 0.1)
		cam_nodes[id]["node"].visible = true
	if film_path == "":
		pose = null
		if view == "monitor":
			pose = definition["monitor"]
		elif own.has(view):
			pose = own[view]
	if pose != null:  # do not look at the inside of the camera, or of her head
		var id = pose.get("id")
		if id != null and cam_nodes.has(id):
			cam_nodes[id]["node"].visible = false
		var eye := Vector2(pose["at"][0], pose["at"][1])
		if eye.distance_to(Vector2(body_node.position.x, body_node.position.z)) < 0.7 and float(pose["height"]) < 3.0:
			body_node.visible = false


func _hud() -> void:
	if world_state.is_empty():
		hud.text = "世界不在線上（%s:%d），每 %d 秒重試" % [host, port, int(RETRY)]
		ticker.text = ""
		return
	var t := time_info
	var line := "第 %d 天  %s（%s）   %s季第 %d／%d 天，第 %d 年   %s  %d °C" % [
		int(t["day"]), t["clock"], ZH_PHASE.get(t["phase"], t["phase"]), ZH_SEASON.get(t["season"], t["season"]),
		int(t["season_day"]), int(t["season_days"]), int(t["year"]),
		ZH_WEATHER.get(weather_info["kind"], weather_info["kind"]), int(weather_info["temp_c"])]
	var b: Dictionary = world_state["body"]
	var who := "Aether 不在世界裡（身體留在原地）"
	if agent != null:
		who = "Aether 在世界裡"
		if b["walk"] != null:
			who += "，正走向 %s" % b["walk"]["name"]
		if b["holding"] != null and world_state["objects"].has(b["holding"]):
			who += "，手上拿著 %s" % world_state["objects"][b["holding"]]["name"]
	if not connected:
		who += "   （連線中斷，畫面是最後的狀態）"
	hud.text = line + "\n" + who
	ticker.text = "\n".join(PackedStringArray(events))
	ticker.position = Vector2(18, get_viewport().get_visible_rect().size.y - ticker.get_minimum_size().y - 14)


func _place_camera() -> void:
	if pose != null:
		var base := 0.0 if float(pose["height"]) > 10.0 else height(pose["at"][0], pose["at"][1])
		camera.position = Vector3(pose["at"][0], base + float(pose["height"]), pose["at"][1])
		camera.rotation = Vector3(deg_to_rad(float(pose["pitch"])), -deg_to_rad(float(pose["yaw"])), 0.0)
		focus = camera.position
		return
	var target := Vector3.ZERO
	if follow and body_node != null:
		target = body_node.position + Vector3(0, 1.0, 0)
	focus = focus.lerp(target, 0.1)
	var offset := Vector3(sin(yaw) * cos(pitch), sin(pitch), cos(yaw) * cos(pitch)) * distance
	camera.position = focus + offset
	camera.look_at(focus)


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var button := event as InputEventMouseButton
		if button.button_index == MOUSE_BUTTON_LEFT:
			dragging = button.pressed
		elif button.button_index == MOUSE_BUTTON_WHEEL_UP:
			distance = maxf(3.0, distance * 0.9)
		elif button.button_index == MOUSE_BUTTON_WHEEL_DOWN:
			distance = minf(120.0, distance * 1.1)
	elif event is InputEventMouseMotion and dragging:
		var motion := event as InputEventMouseMotion
		yaw -= motion.relative.x * 0.006
		pitch = clampf(pitch + motion.relative.y * 0.005, 0.08, 1.45)
	elif event is InputEventKey and (event as InputEventKey).pressed:
		var key := (event as InputEventKey).keycode
		if key == KEY_F:
			follow = not follow
			distance = 9.0 if follow else 48.0
			pitch = 0.45 if follow else 0.75
		elif key == KEY_ESCAPE:
			get_tree().quit()
