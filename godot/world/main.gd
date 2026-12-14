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

const COLOURS := {
	"tree": Color(0.2, 0.45, 0.2), "apple": Color(0.8, 0.15, 0.15), "stick": Color(0.55, 0.4, 0.25),
	"basket": Color(0.75, 0.6, 0.35), "stone": Color(0.8, 0.8, 0.8), "rock": Color(0.45, 0.47, 0.45),
	"bench": Color(0.5, 0.35, 0.2), "table": Color(0.5, 0.35, 0.2), "cup": Color(0.6, 0.4, 0.3),
	"lantern": Color(0.85, 0.7, 0.3), "feather": Color(0.7, 0.7, 0.75), "seed": Color(0.4, 0.25, 0.1),
	"twig": Color(0.55, 0.4, 0.25), "hammer": Color(0.5, 0.5, 0.5), "quill": Color(0.9, 0.9, 0.95),
	"cairn": Color(0.6, 0.6, 0.6), "plant": Color(0.3, 0.65, 0.25)}

var server
var definition: Dictionary
var nodes := {}
var body_node: MeshInstance3D
var sun: DirectionalLight3D
var environment: Environment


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
		i += 1
	definition = JSON.parse_string(FileAccess.get_file_as_string("res://world.json"))
	server = Server.new(definition, data)
	var err: int = server.listen(port)
	if err != OK:
		push_error("cannot listen on 127.0.0.1:%d (error %d)" % [port, err])
		get_tree().quit(1)
		return
	_build()
	print("aether-world listening on 127.0.0.1:%d, data in %s, %s" % [port, data, Engine.get_version_info()["string"]])


func _process(_delta: float) -> void:
	if server == null:
		return
	server.poll()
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
		_:
			box.size = Vector3(0.12, 0.12, 0.12)
	return box


func _sync() -> void:
	var rules = server.rules
	var at: Array = rules.body["at"]
	body_node.position = Vector3(at[0], height(at[0], at[1]) + 0.8, at[1])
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
		else:
			y += 0.1
		nodes[id].position = Vector3(p[0], y, p[1])
	var hour: float = rules.hour(server.now())
	var season: Dictionary = rules._season(server.now())
	sun.rotation = Vector3(-PI * (hour - float(season["rise"])) / (float(season["set"]) - float(season["rise"])), 0.4, 0.0)
	var light: float = rules.time(server.now())["light"]
	sun.light_energy = light
	environment.ambient_light_energy = 0.2 + 0.8 * light
