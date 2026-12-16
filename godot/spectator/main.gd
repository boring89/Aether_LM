extends Node3D
## The spectator (M47): a window onto Aether's world, for the user. It only watches.
##
## It connects to the world as a spectator, asks for the whole state twice a second and gets every event
## pushed, and draws what the state says: the land, the things, her, the sun, the weather, the season.
## It never acts and has no way to: the server refuses a spectator's `act`.
##
##   godot --path godot/spectator -- --port 7473 --world ../world/world.json [--shot out.png --shot-after 4]
##   godot --path godot/spectator -- --mirror-shot frame.json --out me.png   (M52: what she sees in the mirror)
##   godot --path godot/spectator -- --eyes-shot frame.json --out ahead.png   (M52: what she sees ahead of her)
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
## Where each part is when she stands at rest (godot/world/ragdoll.gd's "centre at rest"), facing -z.
const REST := [[0, 0.95, 0], [0, 1.12, 0], [0, 1.32, 0], [0, 1.55, 0], [0.21, 1.27, 0], [0.21, 1.0, 0],
	[0.21, 0.78, 0], [-0.21, 1.27, 0], [-0.21, 1.0, 0], [-0.21, 0.78, 0], [0.09, 0.67, 0], [0.09, 0.26, 0],
	[0.09, 0.03, -0.05], [-0.09, 0.67, 0], [-0.09, 0.26, 0], [-0.09, 0.03, -0.05]]
const COMPASS := ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]
const UNCHOSEN := Color(0.93, 0.86, 0.95)  # the white figure, before she chooses anything
const SHOES := Color(0.16, 0.12, 0.1)
## M52: a cel (toon) look in Godot's shader language: two bands of light and a dark outline. No assets.
const TOON_CODE := """shader_type spatial;
uniform vec4 albedo : source_color = vec4(1.0);
uniform float shade : hint_range(0.0, 1.0) = 0.5;
void fragment() {
	ALBEDO = albedo.rgb;
	ROUGHNESS = 1.0;
	SPECULAR = 0.0;
}
void light() {
	float lit = step(0.05, dot(NORMAL, LIGHT)) * step(0.5, ATTENUATION);
	DIFFUSE_LIGHT += mix(shade, 1.0, lit) * LIGHT_COLOR / PI;
}
"""
const OUTLINE_CODE := """shader_type spatial;
render_mode unshaded, cull_front;
uniform vec4 colour : source_color = vec4(0.12, 0.09, 0.12, 1.0);
uniform float width = 0.005;
void vertex() {
	VERTEX += NORMAL * width;
}
void fragment() {
	ALBEDO = colour.rgb;
}
"""
var toon_shader: Shader
var outline_shader: Shader
var body_pose: Array = []
var ragdoll_parts: Array = []  # a holder per part (its place), with the part's mesh as the first child
var part_meshes: Array = []
var dress_nodes: Array = []   # hair, eyes, clothes beyond the parts, the accessory
var dress_key := ""
var mirror_shot := ""         # M52: a frame to draw as she sees it, in the mirror or ahead of her
var shot_kind := ""           # "mirror" or "eyes"
var mirror_rigs: Array = []   # M52: each mirror's glass, its own viewport and the camera reflected in it
const GLASS := Vector2(0.64, 1.72)
const GLASS_LAYER := 1 << 19  # the mirror's own frame and glass: not seen by a reflected camera
const BODY_LAYER := 1 << 18   # her body: not seen through her own eyes, but seen in a mirror
const GLASS_CODE := """shader_type spatial;
render_mode unshaded;
uniform sampler2D view : source_color, filter_linear;
void fragment() {
	ALBEDO = texture(view, vec2(1.0 - UV.x, UV.y)).rgb * 0.94;
}
"""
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
			"--mirror-shot", "--eyes-shot":
				mirror_shot = value
				shot_kind = "mirror" if args[i] == "--mirror-shot" else "eyes"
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
	if mirror_shot != "":
		film_path = mirror_shot  # one frame, drawn as a film frame is, then kept as her picture
		film_out = film_out if film_out != "" else shot_kind + ".png"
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
	if kind == "mirror":
		return _mirror_node()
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
	toon_shader = Shader.new()
	toon_shader.code = TOON_CODE
	outline_shader = Shader.new()
	outline_shader.code = OUTLINE_CODE
	for spec in RAGDOLL:
		var holder := Node3D.new()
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
		part.material_override = _toon(UNCHOSEN)
		part.layers = BODY_LAYER
		holder.add_child(part)
		holder.visible = false
		add_child(holder)
		ragdoll_parts.append(holder)
		part_meshes.append(part)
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
	if mirror_shot != "":
		_shot_frame()
		return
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
	_reflect()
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
			node.rotation.y = 0.0 if o["kind"] == "mirror" else float(hash(id) % 628) / 100.0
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
	var look: Dictionary = world_state.get("look", {})
	var dressed := _chosen(look)
	_dress(look)
	for i in ragdoll_parts.size():
		ragdoll_parts[i].visible = ragdoll or dressed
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
		if dressed:  # M52: a look she chose is drawn on her parts, standing at rest, not on the old figure
			body_node.visible = false
			var heading := body_node.rotation.y + PI
			if walk == null:  # standing: the way the world says she faces
				heading = -deg_to_rad(45.0 * maxi(0, COMPASS.find(str(world_state["body"].get("facing", "north")))))
			_rest(body_node.position, heading)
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


# ---------------------------------------------------------------------- M52: her look, and the mirror

func _toon(colour: Color, width: float = 0.005) -> ShaderMaterial:
	var m := ShaderMaterial.new()
	m.shader = toon_shader
	m.set_shader_parameter("albedo", colour)
	var line := ShaderMaterial.new()
	line.shader = outline_shader
	line.set_shader_parameter("width", width)
	m.next_pass = line
	return m


## A standing mirror whose glass shows the world reflected in it (M52): Godot has no planar reflection, so each
## mirror has a viewport of its own, drawn by a camera at the viewer's eye reflected through the glass, with a
## frustum cut to the glass (its near plane on the glass, so nothing behind the mirror comes into it). The
## picture is turned left for right on the glass, as a mirror turns it.
func _mirror_node() -> Node3D:
	var holder := Node3D.new()
	var frame := MeshInstance3D.new()
	var wood := BoxMesh.new()
	wood.size = Vector3(0.76, 1.86, 0.05)
	frame.mesh = wood
	frame.position.y = 0.95
	frame.material_override = _toon(Color(0.45, 0.3, 0.18))
	frame.layers = GLASS_LAYER
	holder.add_child(frame)
	var viewport := SubViewport.new()
	viewport.size = Vector2i(320, int(320 * GLASS.y / GLASS.x))
	viewport.render_target_update_mode = SubViewport.UPDATE_ALWAYS
	var eye := Camera3D.new()
	eye.projection = Camera3D.PROJECTION_FRUSTUM
	eye.keep_aspect = Camera3D.KEEP_HEIGHT
	eye.size = GLASS.y
	eye.far = 300.0
	eye.cull_mask = 0xFFFFF & ~GLASS_LAYER
	viewport.add_child(eye)
	holder.add_child(viewport)
	var shader := Shader.new()
	shader.code = GLASS_CODE
	for side in [1.0, -1.0]:  # a pane on each face; the one facing the viewer shows the reflection
		var pane := MeshInstance3D.new()
		var quad := QuadMesh.new()
		quad.size = GLASS
		pane.mesh = quad
		pane.position = Vector3(0, 0.95, side * 0.0262)
		pane.rotation.y = 0.0 if side > 0 else PI
		var glass := ShaderMaterial.new()
		glass.shader = shader
		glass.set_shader_parameter("view", viewport.get_texture())
		pane.material_override = glass
		pane.layers = GLASS_LAYER
		holder.add_child(pane)
	mirror_rigs.append({"holder": holder, "eye": eye})
	return holder


## Each mirror's reflected camera, for the camera the picture is drawn through now.
func _reflect() -> void:
	var viewer := get_viewport().get_camera_3d()
	if viewer == null:
		return
	var kept := []
	for rig in mirror_rigs:
		if not is_instance_valid(rig["holder"]):
			continue
		kept.append(rig)
		var holder: Node3D = rig["holder"]
		if not holder.is_inside_tree():
			continue
		var glass := holder.global_transform * Transform3D(Basis.IDENTITY, Vector3(0, 0.95, 0))
		var e := glass.affine_inverse() * viewer.global_position
		if e.z < 0.0:  # seen from the back: the same, from the other face
			glass = glass * Transform3D(Basis(Vector3.UP, PI), Vector3.ZERO)
			e = Vector3(-e.x, e.y, -e.z)
		var near := maxf(e.z, 0.02)
		var eye: Camera3D = rig["eye"]
		eye.global_transform = glass * Transform3D(Basis(Vector3.UP, PI), Vector3(e.x, e.y, -near))
		eye.near = near
		eye.frustum_offset = Vector2(e.x, -e.y)
	mirror_rigs = kept


func _chosen(look: Dictionary) -> bool:
	if look.is_empty():
		return false
	if look.get("name") != null or look.get("pronouns") != null:
		return true
	for v in look.get("parts", {}).values():
		if v != null:
			return true
	return false


## Each part as it shows: her choice, else what her presentation fills in (the rules' look_now).
func _look_now(look: Dictionary) -> Dictionary:
	var parts: Dictionary = look.get("parts", {})
	var pres = parts.get("presentation")
	var fill: Dictionary = definition["look"]["presentations"].get(pres if pres != null else "", {})
	var out := {}
	for p in definition["look"]["parts"]:
		var v = parts.get(p["id"])
		out[p["id"]] = v if v != null else fill.get(p["id"])
	return out


func _look_option(pid: String, oid) -> Dictionary:
	if oid == null:
		return {}
	for p in definition["look"]["parts"]:
		if p["id"] == pid:
			var options = definition["look"]["colours"] if typeof(p["options"]) == TYPE_STRING else p["options"]
			for o in options:
				if o["id"] == oid:
					return o
	return {}


func _rgb(o: Dictionary, otherwise: Color) -> Color:
	if not o.has("rgb"):
		return otherwise
	return Color(o["rgb"][0], o["rgb"][1], o["rgb"][2])


## A decoration on one of her parts (index into RAGDOLL), in that part's own frame: -z is her front.
func _deco(part: int, mesh: Mesh, colour: Color, at: Vector3, turn := Vector3.ZERO, size := Vector3.ONE) -> void:
	var node := MeshInstance3D.new()
	node.mesh = mesh
	node.material_override = _toon(colour, 0.003)
	node.position = at
	node.rotation = turn
	node.scale = size
	node.layers = BODY_LAYER
	ragdoll_parts[part].add_child(node)
	dress_nodes.append(node)


func _ball(r: float) -> SphereMesh:
	var m := SphereMesh.new()
	m.radius = r
	m.height = r * 2.0
	return m


func _cube(x: float, y: float, z: float) -> BoxMesh:
	var m := BoxMesh.new()
	m.size = Vector3(x, y, z)
	return m


func _rod(r: float, h: float) -> CapsuleMesh:
	var m := CapsuleMesh.new()
	m.radius = r
	m.height = h
	return m


func _cone(top: float, bottom: float, h: float) -> CylinderMesh:
	var m := CylinderMesh.new()
	m.top_radius = top
	m.bottom_radius = bottom
	m.height = h
	return m


func _ring(inner: float, outer: float) -> TorusMesh:
	var m := TorusMesh.new()
	m.inner_radius = inner
	m.outer_radius = outer
	return m


## Her look on her parts: colours, build, hair, eyes, clothes and the accessory. Built again only on a change.
func _dress(look: Dictionary) -> void:
	var now := _look_now(look) if not look.is_empty() else {}
	var key := JSON.stringify(now)
	if key == dress_key:
		return
	dress_key = key
	for node in dress_nodes:
		node.queue_free()
	dress_nodes = []
	if not _chosen(look):
		for i in part_meshes.size():
			part_meshes[i].material_override = _toon(UNCHOSEN)
			part_meshes[i].scale = Vector3.ONE
		return
	var skin := _rgb(_look_option("skin", now["skin"]), UNCHOSEN)
	var top = now["top"]
	var bottom = now["bottom"]
	var top_o := _look_option("top", top)
	var bottom_o := _look_option("bottom", bottom)
	var clothed: bool = top != null or bottom != null or now["top-colour"] != null or now["bottom-colour"] != null
	var shirt := _rgb(_look_option("top-colour", now["top-colour"]), Color(0.85, 0.85, 0.85) if top != null else skin)
	var legs := _rgb(_look_option("bottom-colour", now["bottom-colour"]), Color(0.3, 0.32, 0.38) if bottom != null else skin)
	if top == null and now["top-colour"] != null:
		top_o = {"sleeves": "short"}
	if bottom == null and now["bottom-colour"] != null:
		bottom_o = {"legs": "long"}
	var sleeves: String = top_o.get("sleeves", "none")
	var cut: String = bottom_o.get("legs", "none")
	var colours := [legs, shirt, shirt, skin, shirt, shirt, skin, shirt, shirt, skin, legs, legs, SHOES, legs, legs, SHOES]
	if top == null and now["top-colour"] == null:
		colours[1] = skin
		colours[2] = skin
	if sleeves != "long":
		colours[5] = skin
		colours[8] = skin
	if sleeves == "none":
		colours[4] = skin
		colours[7] = skin
	if cut == "none":
		colours[0] = skin
	if cut in ["none", "skirt", "long-skirt"]:
		colours[10] = skin
		colours[13] = skin
	if cut != "long":
		colours[11] = skin
		colours[14] = skin
	if not clothed:
		colours[12] = skin
		colours[15] = skin
	var width := float(_look_option("build", now["build"]).get("width", 1.0))
	for i in part_meshes.size():
		part_meshes[i].material_override = _toon(colours[i])
		part_meshes[i].scale = Vector3.ONE if i == 3 else Vector3(width, 1.0, width)
	# clothes beyond the parts
	if cut == "skirt":
		_deco(0, _cone(0.15 * width, 0.25 * width, 0.32), legs, Vector3(0, -0.12, 0))
	elif cut == "long-skirt":
		_deco(0, _cone(0.15 * width, 0.3 * width, 0.78), legs, Vector3(0, -0.35, 0))
	if top == "hoodie":
		var hood := _ball(0.115)
		hood.is_hemisphere = true
		_deco(2, hood, shirt.darkened(0.1), Vector3(0, 0.1, 0.09), Vector3(1.25, 0, 0))
	elif top == "jacket":
		_deco(2, _cube(0.025, 0.22, 0.006), shirt.darkened(0.35), Vector3(0, 0, -0.092 * width))
	elif top == "shirt":
		for side in [-1.0, 1.0]:
			_deco(2, _cube(0.07, 0.02, 0.05), shirt.lightened(0.3), Vector3(side * 0.045, 0.11, -0.07), Vector3(0, 0, side * 0.3))
	elif top == "tunic":
		_deco(0, _cube(0.31 * width, 0.22, 0.19 * width), shirt, Vector3(0, -0.04, 0))
	# eyes
	if now["eyes"] != null:
		var iris := _rgb(_look_option("eyes", now["eyes"]), Color(0.2, 0.2, 0.2))
		for side in [-1.0, 1.0]:
			_deco(3, _ball(0.017), iris, Vector3(side * 0.036, 0.0, -0.093), Vector3.ZERO, Vector3(1.0, 1.35, 0.5))
	_hair(now["hair"], _rgb(_look_option("hair-colour", now["hair-colour"]), UNCHOSEN.darkened(0.15)), skin)
	_accessory(now["accessory"], width)


func _hair(style, colour: Color, skin: Color) -> void:
	if style == null or style == "none":
		return
	var cap := _ball(0.109)
	cap.is_hemisphere = true
	if style == "shaved":
		var close := _ball(0.1025)
		close.is_hemisphere = true
		_deco(3, close, colour.lerp(skin, 0.5), Vector3(0, -0.005, 0.01), Vector3(0.35, 0, 0))
		return
	_deco(3, cap, colour, Vector3(0, -0.006, 0.012), Vector3(0.38, 0, 0))
	_deco(3, _cube(0.15, 0.035, 0.03), colour, Vector3(0, 0.055, -0.085), Vector3(-0.35, 0, 0))  # a fringe
	match style:
		"spiky":
			for k in 7:
				var a := TAU * k / 7.0
				_deco(3, _cone(0.0, 0.032, 0.1), colour, Vector3(sin(a) * 0.07, 0.085, cos(a) * 0.07 + 0.01),
					Vector3(cos(a) * 0.7, 0, -sin(a) * 0.7))
		"bob":
			_deco(3, _cube(0.2, 0.13, 0.08), colour, Vector3(0, -0.04, 0.05))
			for side in [-1.0, 1.0]:
				_deco(3, _cube(0.035, 0.13, 0.11), colour, Vector3(side * 0.098, -0.04, -0.005))
		"long":
			_deco(3, _cube(0.21, 0.38, 0.05), colour, Vector3(0, -0.14, 0.095))
			for side in [-1.0, 1.0]:
				_deco(3, _cube(0.035, 0.27, 0.05), colour, Vector3(side * 0.1, -0.1, -0.015))
		"ponytail":
			_deco(3, _ball(0.025), colour.darkened(0.2), Vector3(0, 0.02, 0.105))
			_deco(3, _rod(0.032, 0.28), colour, Vector3(0, -0.1, 0.135), Vector3(0.25, 0, 0))
		"twin-tails":
			for side in [-1.0, 1.0]:
				_deco(3, _ball(0.022), colour.darkened(0.2), Vector3(side * 0.095, 0.035, 0.045))
				_deco(3, _rod(0.03, 0.32), colour, Vector3(side * 0.13, -0.1, 0.06), Vector3(0, 0, side * 0.15))
		"braid":
			for k in 5:
				_deco(3, _ball(0.03 - 0.002 * k), colour, Vector3(0, -0.05 - 0.055 * k, 0.1 + 0.004 * k))
		"bun":
			_deco(3, _ball(0.05), colour, Vector3(0, 0.075, 0.07))


func _accessory(kind, width: float) -> void:
	if kind == null or kind == "none":
		return
	var c := _rgb(_look_option("accessory", kind), Color(0.3, 0.3, 0.3))
	match kind:
		"ribbon":
			for side in [-1.0, 1.0]:
				_deco(3, _cube(0.06, 0.04, 0.015), c, Vector3(side * 0.035, 0.09, 0.07), Vector3(0.4, 0, side * 0.4))
			_deco(3, _ball(0.015), c.darkened(0.2), Vector3(0, 0.09, 0.075))
		"glasses":
			for side in [-1.0, 1.0]:
				_deco(3, _ring(0.017, 0.022), c, Vector3(side * 0.036, 0.003, -0.104), Vector3(PI / 2.0, 0, 0))
				_deco(3, _cube(0.004, 0.004, 0.09), c, Vector3(side * 0.097, 0.006, -0.055))
			_deco(3, _cube(0.022, 0.004, 0.004), c, Vector3(0, 0.006, -0.105))
		"hat":
			_deco(3, _cone(0.165, 0.165, 0.012), c, Vector3(0, 0.075, 0.005), Vector3(0.12, 0, 0))
			_deco(3, _cone(0.112, 0.118, 0.09), c, Vector3(0, 0.12, 0.012), Vector3(0.12, 0, 0))
		"scarf":
			_deco(2, _ring(0.06 * width, 0.1 * width), c, Vector3(0, 0.115, 0), Vector3.ZERO, Vector3(1.0, 1.8, 1.0))
			_deco(2, _cube(0.06, 0.17, 0.02), c, Vector3(0.06, 0.02, -0.1 * width))
		"headband":
			_deco(3, _ring(0.1, 0.113), c, Vector3(0, 0.03, 0.01), Vector3(0.38, 0, 0), Vector3(1.0, 0.6, 1.0))
		"flower":
			for k in 5:
				var a := TAU * k / 5.0
				_deco(3, _ball(0.016), c, Vector3(0.08, 0.075 + sin(a) * 0.018, -0.03 + cos(a) * 0.018))
			_deco(3, _ball(0.012), Color(0.95, 0.55, 0.15), Vector3(0.086, 0.075, -0.03))
		"hair-clip":
			_deco(3, _cube(0.045, 0.012, 0.012), c, Vector3(0.07, 0.07, -0.065), Vector3(0, 0.3, 0.5))


## Her parts standing at rest at `at` (her feet), turned by `heading` (0: facing -z, north).
func _rest(at: Vector3, heading: float) -> void:
	var turn := Basis(Vector3.UP, heading)
	for i in ragdoll_parts.size():
		var c: Array = REST[i]
		ragdoll_parts[i].transform = Transform3D(turn, at + turn * Vector3(c[0], c[1], c[2]))


## M52: the one frame of --mirror-shot or --eyes-shot: her, standing at rest, drawn as she sees it. In the
## mirror: from her eyes towards the nearest mirror's glass, which shows her and the world behind her, turned
## left for right as a mirror does. Ahead: from her eyes the way she faces, her own body not drawn. No words.
func _shot_frame() -> void:
	if film_wait == 0:
		var frame: Dictionary = film[0]
		world_state = frame["state"]
		time_info = frame["time"]
		weather_info = frame["weather"]
		agent = frame.get("agent")
		body_pose = []
		_sync(1.0)
		var b: Array = world_state["body"]["at"]
		var her := Vector2(b[0], b[1])
		var feet := _on_ground(her.x, her.y)
		var angle := deg_to_rad(45.0 * maxi(0, COMPASS.find(str(world_state["body"].get("facing", "north")))))
		var towards := Vector2(sin(angle), -cos(angle))
		var glass := Vector3.ZERO
		if shot_kind == "mirror":
			var best := 1e9
			for id in world_state["objects"]:
				var o: Dictionary = world_state["objects"][id]
				if o.get("mirror", false) and o["at"] != null:
					var there := Vector2(o["at"][0], o["at"][1])
					if there.distance_to(her) < best:
						best = there.distance_to(her)
						glass = _on_ground(there.x, there.y) + Vector3(0, 0.95, 0)
			if best < 1e9 and Vector2(glass.x, glass.z).distance_to(her) > 0.05:
				towards = (Vector2(glass.x, glass.z) - her).normalized()
		_rest(feet, atan2(-towards.x, -towards.y))
		_dress(world_state.get("look", {}))
		for i in ragdoll_parts.size():
			ragdoll_parts[i].visible = true
		if shot_kind == "eyes":  # her own body is not in her view, but it is in a mirror she looks at
			camera.cull_mask = 0xFFFFF & ~BODY_LAYER
		body_node.visible = false
		for id in cam_nodes:
			cam_nodes[id]["node"].visible = false
		var eye := feet + Vector3(0, 1.57, 0) + Vector3(towards.x, 0, towards.y) * 0.14
		camera.near = 0.03
		camera.position = eye
		if shot_kind == "mirror" and glass != Vector3.ZERO:
			camera.fov = 66.0
			camera.look_at(glass + Vector3(0, 0.4, 0))  # the glass, her face in it towards the top
		else:
			camera.fov = 70.0
			camera.look_at(eye + Vector3(towards.x, -0.14, towards.y))
	film_wait += 1
	_reflect()
	if film_wait >= 5:
		get_viewport().get_texture().get_image().save_png(film_out)
		print("spectator: her picture (%s) is in %s" % [shot_kind, film_out])
		get_tree().quit()
