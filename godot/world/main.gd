extends Node3D
## Aether's world (M45): the scene, and the loop that runs the server.
##
##   godot --headless --path godot/world -- --port 7471 --data /path/to/data
##
## Headless there is nothing to draw, but the scene is real: run without --headless and the same
## process shows the world in a window. The rules live in world.gd and know nothing of this scene; each
## frame the nodes are moved to where the rules say things are. Everything is made of primitives, so
## there are no assets and no licences to keep.

const Server := preload("res://server.gd")
const Ragdoll := preload("res://ragdoll.gd")
## M51: what stops her: the ground (made from the same heights) and the things that do not move.
const SOLID := {"tree": [0.35, 3.0], "rock": [0.6, 1.6], "bench": [1.5, 0.45, 0.4], "table": [0.9, 0.75, 0.9],
	"cairn": [0.3, 0.5]}
const POSE_EVERY := 0.1  # s between pose records while she moves

const COLOURS := {
	"tree": Color(0.2, 0.45, 0.2), "apple": Color(0.8, 0.15, 0.15), "stick": Color(0.55, 0.4, 0.25),
	"basket": Color(0.75, 0.6, 0.35), "stone": Color(0.8, 0.8, 0.8), "rock": Color(0.45, 0.47, 0.45),
	"bench": Color(0.5, 0.35, 0.2), "table": Color(0.5, 0.35, 0.2), "cup": Color(0.6, 0.4, 0.3),
	"lantern": Color(0.85, 0.7, 0.3), "feather": Color(0.7, 0.7, 0.75), "seed": Color(0.4, 0.25, 0.1),
	"twig": Color(0.55, 0.4, 0.25), "hammer": Color(0.5, 0.5, 0.5), "quill": Color(0.9, 0.9, 0.95),
	"cairn": Color(0.6, 0.6, 0.6), "plant": Color(0.3, 0.65, 0.25), "mirror": Color(0.75, 0.8, 0.85)}

var server
var definition: Dictionary
var nodes := {}
var body_node: MeshInstance3D
var sun: DirectionalLight3D
var environment: Environment
var body_kind := "ragdoll"  # or "line": the M45 body that walks a straight line (the smoke test's reference)
var ragdoll = null
var solids := {}  # object id -> StaticBody3D
var pose_at := 0.0
var last_pose := []


func _ready() -> void:
	Engine.max_fps = 20
	get_tree().auto_accept_quit = false
	var args := OS.get_cmdline_user_args()
	var port := 7471
	var data := ProjectSettings.globalize_path("user://world")
	var i := 0
	while i < args.size():
		if args[i] == "--port" and i + 1 < args.size():
			port = int(args[i + 1])
			i += 1
		elif args[i] == "--data" and i + 1 < args.size():
			data = args[i + 1]
			i += 1
		elif args[i] == "--body" and i + 1 < args.size():
			body_kind = args[i + 1]
			i += 1
		i += 1
	definition = JSON.parse_string(FileAccess.get_file_as_string("res://world.json"))
	if not body_kind in ["ragdoll", "line"]:
		push_error("--body is ragdoll or line")
		get_tree().quit(1)
		return
	server = Server.new(definition, data, body_kind)
	var err: int = server.listen(port)
	if err != OK:
		push_error("cannot listen on 127.0.0.1:%d (error %d)" % [port, err])
		get_tree().quit(1)
		return
	_build()
	if body_kind == "ragdoll":
		_build_ragdoll()
	print("aether-world listening on 127.0.0.1:%d, data in %s, %s, body: %s" % [port, data,
		Engine.get_version_info()["string"], body_kind])


func _process(_delta: float) -> void:
	if server == null:
		return
	server.poll()
	if ragdoll != null:
		_drive()
	_sync()


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_CLOSE_REQUEST:
		if server != null:
			server.shutdown()
			server = null
		get_tree().quit()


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


func _material(colour: Color) -> StandardMaterial3D:
	var m := StandardMaterial3D.new()
	m.albedo_color = colour
	return m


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
				st.add_vertex(Vector3(c.x, height(c.x, c.y), c.y))
	st.generate_normals()
	var ground := MeshInstance3D.new()
	ground.name = "Ground"
	ground.mesh = st.commit()
	ground.material_override = _material(Color(0.35, 0.55, 0.3))
	add_child(ground)
	if body_kind == "ragdoll":
		var land := StaticBody3D.new()
		land.name = "Land"
		var shape := CollisionShape3D.new()
		shape.shape = ground.mesh.create_trimesh_shape()
		land.add_child(shape)
		var grass := PhysicsMaterial.new()
		grass.friction = 0.9
		land.physics_material_override = grass
		add_child(land)

	var pond: Dictionary = definition["pond"]
	var water := MeshInstance3D.new()
	water.name = "Water"
	var disc := CylinderMesh.new()
	disc.top_radius = float(pond["radius"]) * 0.8
	disc.bottom_radius = disc.top_radius
	disc.height = 0.05
	water.mesh = disc
	water.material_override = _material(Color(0.2, 0.4, 0.7, 0.8))
	water.position = Vector3(pond["at"][0], -0.3, pond["at"][1])
	add_child(water)

	body_node = MeshInstance3D.new()
	body_node.name = "Aether"
	var capsule := CapsuleMesh.new()
	capsule.radius = 0.25
	capsule.height = 1.6
	body_node.mesh = capsule
	body_node.material_override = _material(Color(0.9, 0.85, 1.0))
	add_child(body_node)

	sun = DirectionalLight3D.new()
	sun.name = "Sun"
	add_child(sun)
	var sky := Sky.new()
	sky.sky_material = ProceduralSkyMaterial.new()
	environment = Environment.new()
	environment.background_mode = Environment.BG_SKY
	environment.sky = sky
	environment.ambient_light_source = Environment.AMBIENT_SOURCE_SKY
	var world_environment := WorldEnvironment.new()
	world_environment.environment = environment
	add_child(world_environment)
	var camera := Camera3D.new()
	camera.name = "Overview"
	camera.position = Vector3(0, 28, 38)
	add_child(camera)
	camera.look_at(Vector3(0, 0, 0))


func _shape(kind: String) -> Mesh:
	var box := BoxMesh.new()
	match kind:
		"tree":
			var crown := SphereMesh.new()
			crown.radius = 2.5
			crown.height = 5.0
			return crown
		"apple", "stone":
			var ball := SphereMesh.new()
			ball.radius = 0.08
			ball.height = 0.16
			return ball
		"rock":
			var boulder := SphereMesh.new()
			boulder.radius = 0.6
			boulder.height = 1.0
			return boulder
		"stick":
			box.size = Vector3(0.7, 0.04, 0.04)
		"basket":
			box.size = Vector3(0.4, 0.25, 0.3)
		"bench":
			box.size = Vector3(1.5, 0.45, 0.4)
		"table":
			box.size = Vector3(0.9, 0.75, 0.9)
		"mirror":  # M52: drawn only; not a solid, so her walks are as before
			box.size = Vector3(0.7, 1.8, 0.06)
		_:
			box.size = Vector3(0.12, 0.12, 0.12)
	return box


# ---------------------------------------------------------------------- M51: her body in the physics

func _build_ragdoll() -> void:
	ragdoll = Ragdoll.new()
	ragdoll.name = "Body"
	ragdoll.debug = OS.has_environment("AETHER_RAGDOLL_DEBUG")
	add_child(ragdoll)
	var gait_file := "res://gait.json"
	if FileAccess.file_exists(gait_file):
		var given = JSON.parse_string(FileAccess.get_file_as_string(gait_file))
		if typeof(given) == TYPE_DICTIONARY:
			for k in given:
				ragdoll.gait[k] = float(given[k])
	_walk_controller(server.rules.skills["walk"]["params"] if server.rules.skills.has("walk") else {})
	var at: Array = server.rules.body["at"]
	var yaw := _yaw(server.rules.body["facing"])
	ragdoll.build(Vector3(at[0], height(at[0], at[1]) + 0.02, at[1]), yaw)
	ragdoll.arrived.connect(_on_arrived)
	ragdoll.fell.connect(_on_fell)
	ragdoll.blocked.connect(_on_blocked)
	server.motor = ragdoll
	server.happened.connect(_on_event)
	var posture: String = server.rules.body["posture"]
	if posture == "lying":
		ragdoll.lie()
	elif posture == "sitting":
		_sit()


static func _yaw(facing: String) -> float:
	var i: int = ["north", "north-west", "west", "south-west", "south", "south-east", "east", "north-east"].find(facing)
	return maxi(i, 0) * PI / 4.0  # 0 faces -Z, which the rules call north


func _sit() -> void:
	var rules = server.rules
	var seat = rules.body["seat"]
	if seat != null and rules.objects.has(seat):
		var p: Array = rules.where(rules.objects[seat])
		ragdoll.sit(float(rules.objects[seat]["seat"]), Vector3(p[0], height(p[0], p[1]), p[1]))
	else:
		ragdoll.sit(0.0, null)


## Each frame: the physics says where she is; the rules say what she is doing.
func _drive() -> void:
	var rules = server.rules
	var p: Vector2 = ragdoll.where()
	rules.body["at"] = [p.x, p.y]
	var f: Vector3 = ragdoll._forward()
	rules.body["facing"] = rules.direction(f.x, f.z)
	var walk = rules.body["walk"]
	var posture: String = rules.body["posture"]
	if walk != null:
		var to := Vector2(walk["to"][0], walk["to"][1])
		if ragdoll.mode == "stand" and (ragdoll.goal == null or ragdoll.goal != to):
			ragdoll.walk_to(to)
	elif ragdoll.mode == "walk":
		ragdoll.stop()
	if posture == "standing" and ragdoll.mode in ["sit", "lie", "limp"]:
		ragdoll.get_up()
	elif posture == "lying" and ragdoll.mode in ["stand", "sit"]:
		ragdoll.lie()
	elif posture == "sitting" and ragdoll.mode == "stand":
		_sit()
	var t := Time.get_ticks_msec() / 1000.0
	if t - pose_at >= POSE_EVERY:
		var now_pose: Array = ragdoll.pose()
		if _moved(now_pose):
			pose_at = t
			last_pose = now_pose
			server.record_pose(now_pose)


func _moved(now_pose: Array) -> bool:
	if last_pose.size() != now_pose.size():
		return true
	for i in now_pose.size():
		for k in 3:
			if absf(now_pose[i][k] - last_pose[i][k]) > 0.01:
				return true
	return false


func _on_arrived(numbers: Dictionary) -> void:
	var ms := int(Server.now() * 1000.0) + 1
	server.rules.tick(ms / 1000.0)
	server.rules.arrive(ms / 1000.0, numbers)
	server.flush()
	server.save()


func _on_blocked(numbers: Dictionary) -> void:
	var ms := int(Server.now() * 1000.0) + 1
	server.rules.tick(ms / 1000.0)
	server.rules.halt(ms / 1000.0, numbers)
	server.flush()
	server.save()


func _on_fell(numbers: Dictionary) -> void:
	var ms := int(Server.now() * 1000.0) + 1
	var p: Vector2 = ragdoll.where()
	server.rules.body["at"] = [p.x, p.y]
	server.rules.tick(ms / 1000.0)
	server.rules.fall(ms / 1000.0, numbers)
	server.flush()
	server.save()


## M43 S7: her walking controller's numbers, from her practice at sleep: the gait, and how much of the helping hand
## (M51's 400 N·m upright, 400 N lift, 600 N lead) she still walks with.
func _walk_controller(params: Dictionary) -> void:
	for k in params:
		if k == "help":
			var share := clampf(float(params[k]), 0.0, 1.0)
			ragdoll.walk_limit = 400.0 * share
			ragdoll.lift_limit = 400.0 * share
			ragdoll.lead_limit = 600.0 * share
		elif k.begins_with("w-") and k.substr(2).is_valid_int():  # M43: her learned feedback, weight by weight
			var i := int(k.substr(2))
			if ragdoll.policy.size() != ragdoll.POLICY_IN * ragdoll.POLICY_OUT:
				ragdoll.policy = []
				ragdoll.policy.resize(ragdoll.POLICY_IN * ragdoll.POLICY_OUT)
				ragdoll.policy.fill(0.0)
			if i < ragdoll.policy.size():
				ragdoll.policy[i] = float(params[k])
		elif ragdoll.gait.has(k.replace("-", "_")):  # the world's names have hyphens, the gait's underscores
			ragdoll.gait[k.replace("-", "_")] = float(params[k])


func _on_event(e: Dictionary) -> void:
	if e["kind"] == "controller" and e.get("data", {}).get("skill", "") == "walk":
		_walk_controller(e["data"]["params"])
	if e["kind"] in ["pick_up", "place", "plant", "fill", "water", "make", "break"]:
		ragdoll.gesture("reach")
	elif e["kind"] == "throw":
		ragdoll.gesture("throw")
	if e["kind"] in ["pick_up", "place", "plant", "throw", "drop", "make", "break"] and ragdoll != null:
		# M43 hands: her right hand closes round what she holds, gently, and opens when it is let go. What she
		# holds is still the rules' (the physics grasp is practised apart, tools/grasp_try.gd)
		var holding: bool = server.rules.body["holding"] != null
		ragdoll.grip("r", 0.5 if holding else 0.0, 0.5 if holding else 0.0, 0.3)


func _solids() -> void:
	var rules = server.rules
	for id in solids.keys():
		if not rules.objects.has(id):
			solids[id].queue_free()
			solids.erase(id)
	for id in rules.objects:
		var o: Dictionary = rules.objects[id]
		if solids.has(id) or not SOLID.has(o["kind"]) or o["at"] == null:
			continue
		var size: Array = SOLID[o["kind"]]
		var b := StaticBody3D.new()
		var shape := CollisionShape3D.new()
		var y := height(o["at"][0], o["at"][1])
		if size.size() == 3:
			var box := BoxShape3D.new()
			box.size = Vector3(size[0], size[1], size[2])
			shape.shape = box
			b.position = Vector3(o["at"][0], y + size[1] / 2.0, o["at"][1])
		else:
			var c := CylinderShape3D.new()
			c.radius = size[0]
			c.height = size[1]
			shape.shape = c
			b.position = Vector3(o["at"][0], y + size[1] / 2.0, o["at"][1])
		b.add_child(shape)
		add_child(b)
		solids[id] = b


func _sync() -> void:
	if ragdoll != null:
		_solids()
	var rules = server.rules
	var at: Array = rules.body["at"]
	body_node.position = Vector3(at[0], height(at[0], at[1]) + 0.8, at[1])
	body_node.visible = ragdoll == null
	for id in nodes.keys():
		if not rules.objects.has(id):  # broken, used up or planted
			nodes[id].queue_free()
			nodes.erase(id)
	for id in rules.objects:
		var o: Dictionary = rules.objects[id]
		if not nodes.has(id):  # there from the start, or made, fallen or grown since
			var node := MeshInstance3D.new()
			node.name = id
			node.material_override = _material(COLOURS.get(o["kind"], Color.GRAY))
			add_child(node)
			nodes[id] = node
		var p: Array = rules.where(o)
		var y := height(p[0], p[1])
		var tall := 0.0
		if o["plant"] != null:
			tall = clampf(float(o["plant"]["growth"]) / 9.0, 0.05, 1.0) * 4.0
			if nodes[id].get_meta("tall", -1.0) != snappedf(tall, 0.1):
				var crown := SphereMesh.new()
				crown.radius = maxf(0.08, tall * 0.4)
				crown.height = maxf(0.16, tall)
				nodes[id].mesh = crown
				nodes[id].set_meta("tall", snappedf(tall, 0.1))
		elif nodes[id].mesh == null:
			nodes[id].mesh = _shape(o["kind"])
		if o["held"]:
			y += 1.0
		elif o["in"] != null:
			y += 0.8
		elif o["kind"] == "tree":
			y += 3.0
		elif o["plant"] != null:
			y += tall / 2.0
		elif o["kind"] == "mirror":
			y += 0.9
		else:
			y += 0.1
		nodes[id].position = Vector3(p[0], y, p[1])
	var hour: float = rules.hour(server.now())
	var season: Dictionary = rules._season(server.now())
	sun.rotation = Vector3(-PI * (hour - float(season["rise"])) / (float(season["set"]) - float(season["rise"])), 0.4, 0.0)
	var light: float = rules.time(server.now())["light"]
	sun.light_energy = light
	environment.ambient_light_energy = 0.2 + 0.8 * light
