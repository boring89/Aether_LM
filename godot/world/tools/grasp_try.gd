extends SceneTree
## M43: her grasp practice. One hand alone (moved like an arm would move it) picks a thing up off the ground with
## its five fingers in grasp mode, lifts it, holds it, and the physics says whether it stayed in the hand.
##   godot --headless --path godot/world --fixed-fps 120 --script res://tools/grasp_try.gd -- score '<json>'
## The json: the grasp numbers (open, fingers, thumb, squeeze, depth, offset, close_time) and the thing
## ("thing": box, stick, ball, stone, cup; "shake": metres of side to side while holding). One line out:
##   SCORE <rise m> <held 0/1> <slip m> <seconds>
## Touch stays numbers for the controller and the measure ([[body-touch-numbers-only]]).

const Ragdoll := preload("res://ragdoll.gd")

const THINGS := {
	# shape, size, mass kg, friction
	"box": ["box", [0.05, 0.05, 0.05], 0.12, 0.8],
	"stick": ["cylinder", [0.018, 0.16], 0.1, 0.7],
	"ball": ["sphere", [0.032], 0.15, 0.6],
	"stone": ["box", [0.055, 0.045, 0.06], 0.5, 0.7],
	"cup": ["cylinder", [0.035, 0.09], 0.2, 0.5],
}

var body
var thing: RigidBody3D
var frame := 0
var p := {"open": -0.8, "fingers": 0.8, "thumb": 0.8, "squeeze": 0.8, "depth": 0.6, "offset": 0.0,
	"close_time": 0.5}
var shake := 0.0
var size_y := 0.05
var hand_from: Transform3D
var start_y := 0.0
var closed_at := 0.0


func _init() -> void:
	process_frame.connect(_setup, CONNECT_ONE_SHOT)


func _setup() -> void:
	var args := OS.get_cmdline_user_args()
	var given: Dictionary = JSON.parse_string(args[1]) if args.size() > 1 else {}
	var kind := str(given.get("thing", "box"))
	shake = float(given.get("shake", 0.0))
	for k in p:
		if given.has(k):
			p[k] = float(given[k])
	var ground := StaticBody3D.new()
	var gs := CollisionShape3D.new()
	var gb := BoxShape3D.new()
	gb.size = Vector3(4, 1, 4)
	gs.shape = gb
	ground.add_child(gs)
	ground.position = Vector3(0, -0.5, 0)
	root.add_child(ground)
	var spec: Array = THINGS[kind]
	thing = RigidBody3D.new()
	thing.mass = spec[2]
	var m := PhysicsMaterial.new()
	m.friction = spec[3]
	thing.physics_material_override = m
	thing.collision_layer = 1
	thing.collision_mask = 1 | 2
	var cs := CollisionShape3D.new()
	match spec[0]:
		"box":
			var b := BoxShape3D.new()
			b.size = Vector3(spec[1][0], spec[1][1], spec[1][2])
			cs.shape = b
			size_y = spec[1][1]
		"sphere":
			var s := SphereShape3D.new()
			s.radius = spec[1][0]
			cs.shape = s
			size_y = spec[1][0] * 2.0
		"cylinder":
			var c := CylinderShape3D.new()
			c.radius = spec[1][0]
			c.height = spec[1][1]
			cs.shape = c
			size_y = spec[1][1]
	thing.add_child(cs)
	root.add_child(thing)
	var place: Array = given.get("at", [0.0, 0.0])  # where the thing stands, off the middle by a little
	thing.position = Vector3(float(place[0]), size_y / 2.0, float(place[1]))
	start_y = size_y / 2.0
	body = Ragdoll.new()
	root.add_child(body)
	# the gap between the fingers and the thumb is at x -0.0175 of the hand's centre: put it over the thing, high up
	hand_from = Transform3D(Basis.IDENTITY, Vector3(0.0175 + p["offset"], size_y + 0.25, 0))
	body.build_hand(hand_from, "r")
	body.grip("r", p["open"], p["open"], 1.0)
	physics_frame.connect(_tick)


## The hand's height: its lower edge stays above the thing's top (the fingers, 8 cm, reach down beside it), lower
## by up to 6 cm of ``depth`` (0..1).
func _low() -> float:
	return size_y + 0.085 + (1.0 - clampf(p["depth"], 0.0, 1.0)) * 0.06


func _tick() -> void:
	frame += 1
	var s := frame / 120.0
	var hand: RigidBody3D = body.parts["hand_r"]
	var at: Vector3 = hand_from.origin
	var low := _low()
	var close_end: float = 1.5 + float(p["close_time"])
	if s < 0.5:  # open, high
		pass
	elif s < 1.5:  # down
		at.y = lerpf(hand_from.origin.y, low, (s - 0.5) / 1.0)
	elif s < close_end:  # close
		at.y = low
		var share := clampf((s - 1.5) / maxf(float(p["close_time"]), 0.05), 0.0, 1.0)
		body.grip("r", lerpf(p["open"], p["fingers"], share), lerpf(p["open"], p["thumb"], share), p["squeeze"])
	elif s < close_end + 1.0:  # lift 0.3 m
		at.y = low + 0.3 * (s - close_end)
	else:  # hold, shaken side to side if asked
		at.y = low + 0.3
		at.z = shake * sin((s - close_end - 1.0) * TAU)
	hand.global_transform = Transform3D(Basis.IDENTITY, at)
	if s >= close_end + 3.0:
		var rise := thing.global_position.y - start_y
		var slip := (thing.global_position - (hand.global_position + Vector3(-0.0175, -0.14, 0))).length()
		var held := rise > 0.2 and slip < 0.15
		print("SCORE %.3f %d %.3f %.2f" % [rise, 1 if held else 0, slip, s])
		quit()
