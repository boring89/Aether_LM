extends SceneTree
## M51: try her ragdoll on flat ground, faster than real time, and print what happened.
##   godot --headless --path godot/world --fixed-fps 120 --script res://tools/ragdoll_try.gd -- <plan>

const Ragdoll := preload("res://ragdoll.gd")

var body
var frame := 0
var plan: String

var falls := 0
var best := 0.0
var goal := Vector2(0, -12)
var push := 0.0
var arrived_at := 0
var then = null  # a second goal, set off for the moment she arrives at the first
var from_lying := false  # lie down and get up first, and set off at once
var walked := false


func _init() -> void:
	process_frame.connect(_setup, CONNECT_ONE_SHOT)


func _setup() -> void:
	var args := OS.get_cmdline_user_args()
	plan = args[0] if args.size() > 0 else "stand"
	var unsupported := plan.ends_with("0")
	plan = plan.trim_suffix("0")
	var ground := StaticBody3D.new()
	var shape := CollisionShape3D.new()
	var ground_kind := OS.get_environment("RAGDOLL_GROUND")
	if args.size() > 1 and str(args[1]).contains("\"ground\""):
		ground_kind = JSON.parse_string(args[1])["ground"]
	if ground_kind == "mesh":  # a flat grid of triangles, like the world's land
		var st := SurfaceTool.new()
		st.begin(Mesh.PRIMITIVE_TRIANGLES)
		for ix in 64:
			for iz in 64:
				var x0 := ix - 32.0
				var z0 := iz - 32.0
				var corners := [Vector3(x0, 0, z0), Vector3(x0 + 1, 0, z0), Vector3(x0 + 1, 0, z0 + 1), Vector3(x0, 0, z0 + 1)]
				for index in [0, 1, 2, 0, 2, 3]:
					st.add_vertex(corners[index])
		shape.shape = st.commit().create_trimesh_shape()
		var grass := PhysicsMaterial.new()
		grass.friction = 0.9
		ground.physics_material_override = grass
	elif ground_kind == "height":  # a height field, flat
		var hm := HeightMapShape3D.new()
		hm.map_width = 65
		hm.map_depth = 65
		var data := PackedFloat32Array()
		data.resize(65 * 65)
		hm.map_data = data
		shape.shape = hm
		var grass := PhysicsMaterial.new()
		grass.friction = 0.9
		ground.physics_material_override = grass
	else:
		var box := BoxShape3D.new()
		box.size = Vector3(200, 1, 200)
		shape.shape = box
		if OS.get_environment("RAGDOLL_FRICTION") != "":
			var m := PhysicsMaterial.new()
			m.friction = float(OS.get_environment("RAGDOLL_FRICTION"))
			ground.physics_material_override = m
		ground.position = Vector3(0, -0.5, 0)
	ground.add_child(shape)
	root.add_child(ground)
	var bench := StaticBody3D.new()
	var bs := CollisionShape3D.new()
	var bb := BoxShape3D.new()
	bb.size = Vector3(1.5, 0.45, 0.4)
	bs.shape = bb
	bench.add_child(bs)
	bench.position = Vector3(0, 0.225, 0.45)
	root.add_child(bench)
	body = Ragdoll.new()
	root.add_child(body)
	body.build(Vector3.ZERO, 0.0)
	body.debug = not plan.begins_with("score") or OS.has_environment("AETHER_RAGDOLL_DEBUG")
	if args.size() > 1:
		var given: Dictionary = JSON.parse_string(args[1])
		for k in given:
			if k == "ground":
				continue
			if k == "goal":
				goal = Vector2(given[k][0], given[k][1])
			elif k == "then":
				then = Vector2(given[k][0], given[k][1])
			elif k == "lie":
				from_lying = true
			elif k == "push":
				push = float(given[k])
			elif k == "policy":  # M43: her learned feedback (ragdoll.gd)
				body.policy = given[k]
			elif k == "support":
				body.support = float(given[k])
			elif k in ["walk_limit", "lift_limit", "lead_limit"]:  # M43 S7: how much help the walk gets
				body.set(k, float(given[k]))
			else:
				body.gait[k] = float(given[k])
	if unsupported:
		body.support = 0.0
	body.fell.connect(func(n): falls += 1; print("FELL ", n))
	body.arrived.connect(func(_n): print("ARRIVED t=%.2f at %s" % [body.t, body.where()]))
	physics_frame.connect(_tick)


func _tick() -> void:
	frame += 1
	var s := frame / 120.0
	match plan:
		"score":
			var go_at := 120 * 8 if from_lying else 120
			if from_lying and frame == 120:
				body.lie()
			if from_lying and frame == 120 * 4:
				body.get_up()
			if frame >= go_at and not walked and body.mode == "stand":
				body.walk_to(goal)
				walked = true
			if push != 0.0 and frame == go_at + 120 * 3:
				body.parts["chest"].apply_central_impulse(body._right() * push)
			if walked and body.mode == "stand" and frame > go_at + 120 and arrived_at == 0:
				if then != null:
					body.walk_to(then)
					then = null
				else:
					arrived_at = frame
			var standing_done: bool = arrived_at > 0 and frame - arrived_at >= 120 * 4  # and she stays up
			if body.fallen or standing_done or frame >= go_at + 120 * 30:
				var p: Vector2 = body.where()
				var t_end := ((arrived_at if arrived_at > 0 else frame) - go_at) / 120.0 + 1.0
				print("SCORE %.3f %.3f %d %.2f %.1f" % [p.x, p.y, 1 if body.fallen else 0, t_end, body.support_used])
				quit()
		"contacts":
			if frame % 30 == 0:
				print("foot r %.0f N, l %.0f N; shin r %.0f" % [body.contacts["foot_r"]["force"], body.contacts["foot_l"]["force"], body.contacts["shin_r"]["force"]])
			if frame > 150:
				quit()
		"sign":
			if frame == 1:
				body.parts["pelvis"].freeze = true
				body.mode = "test"
				body.targets["thigh_r"] = Vector3(0.5, 0, 0.3)
				body.targets["shin_r"] = Vector3(-0.8, 0, 0)
				body.targets["upper_arm_l"] = Vector3(1.0, 0.0, -0.5)
			if frame % 12 == 0:
				print("thigh_r ", body.angles("thigh_r"), " shin_r ", body.angles("shin_r"), " arm_l ", body.angles("upper_arm_l"))
			if frame > 240:
				quit()
		"stand":
			if frame == 120 * 3:
				body.parts["chest"].apply_central_impulse(Vector3(0, 0, -25))
			if frame == 120 * 6:
				body.parts["chest"].apply_central_impulse(Vector3(18, 0, 0))
		"walk":
			if frame == 120:
				body.walk_to(Vector2(0, -10))
		"turn":
			if frame == 120:
				body.walk_to(Vector2(6, -6))
			if frame == 120 * 14:
				body.walk_to(Vector2(-4, 2))
		"sit":
			if frame == 120:
				body.sit(0.45)
			if frame == 120 * 5:
				body.get_up()
			if frame == 120 * 10:
				body.lie()
			if frame == 120 * 15:
				body.get_up()
	if frame % 60 == 0 and not plan.begins_with("score"):
		var p: Vector3 = body.parts["pelvis"].global_position
		var h: Vector3 = body.parts["head"].global_position
		var tilt: float = body.parts["pelvis"].global_basis.y.angle_to(Vector3.UP)
		print("%5.1fs %-6s pelvis (%5.2f %4.2f %5.2f) tilt %4.2f head y %4.2f support %6.1f" % [s, body.mode, p.x, p.y, p.z, tilt, h.y, body.support_used])
		body.support_used = 0.0
	if (s >= 26.0 and not plan.begins_with("score")) or (plan == "stand" and s >= 10.0) or (plan == "walk" and s >= 16):
		print("falls ", falls)
		quit()
