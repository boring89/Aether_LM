extends Node3D
## M51: her body as a ragdoll in the engine's physics (Jolt). Fifteen parts on fourteen joints, each joint a
## motor with a strength limit. A few built-in controllers move it: stand, walk, sit, lie, get up, reach.
## See docs/m51.md.
##
## Touch and proprioception stay numbers (the user's M49 rule): contacts per part (force, slip), joint
## angles and the balance are read here, every physics tick, by the controllers, and nowhere else. What
## leaves this node is the pose (for drawing), where she is, and a few plain flags (fallen, arrived).
##
## Frame: feet at the origin, facing -Z, +X is her right. A joint's angles are (x, y, z) in the parent's
## frame: +x bends a limb forward (hip, shoulder, elbow; the knee bends with -x), +z moves a right limb out.

signal fell(numbers: Dictionary)
signal arrived(numbers: Dictionary)
## She cannot get closer: something is in the way.
signal blocked(numbers: Dictionary)

const PARTS := [
	# name, parent, shape, size, mass kg, centre at rest, joint point, limits [xlo, xhi, ylo, yhi, zlo, zhi], strength N·m
	["pelvis", "", "box", [0.30, 0.16, 0.18], 8.0, [0, 0.95, 0], null, null, 0],
	["abdomen", "pelvis", "box", [0.26, 0.18, 0.16], 7.0, [0, 1.12, 0], [0, 1.03, 0], [-0.8, 0.4, -0.4, 0.4, -0.35, 0.35], 300],
	["chest", "abdomen", "box", [0.32, 0.22, 0.18], 12.0, [0, 1.32, 0], [0, 1.21, 0], [-0.5, 0.3, -0.4, 0.4, -0.3, 0.3], 300],
	["head", "chest", "sphere", [0.10], 4.5, [0, 1.55, 0], [0, 1.44, 0], [-0.6, 0.5, -1.1, 1.1, -0.4, 0.4], 50],
	["upper_arm_r", "chest", "capsule", [0.045, 0.30], 1.8, [0.21, 1.27, 0], [0.21, 1.41, 0], [-0.9, 2.8, -1.0, 1.0, -0.2, 2.6], 70],
	["forearm_r", "upper_arm_r", "capsule", [0.04, 0.26], 1.1, [0.21, 1.0, 0], [0.21, 1.12, 0], [0.0, 2.4, -1.2, 1.2, 0, 0], 45],
	["hand_r", "forearm_r", "box", [0.04, 0.16, 0.08], 0.35, [0.21, 0.78, 0], [0.21, 0.87, 0], [-1.0, 1.0, 0, 0, -0.4, 0.4], 10],
	["upper_arm_l", "chest", "capsule", [0.045, 0.30], 1.8, [-0.21, 1.27, 0], [-0.21, 1.41, 0], [-0.9, 2.8, -1.0, 1.0, -2.6, 0.2], 70],
	["forearm_l", "upper_arm_l", "capsule", [0.04, 0.26], 1.1, [-0.21, 1.0, 0], [-0.21, 1.12, 0], [0.0, 2.4, -1.2, 1.2, 0, 0], 45],
	["hand_l", "forearm_l", "box", [0.04, 0.16, 0.08], 0.35, [-0.21, 0.78, 0], [-0.21, 0.87, 0], [-1.0, 1.0, 0, 0, -0.4, 0.4], 10],
	["thigh_r", "pelvis", "capsule", [0.065, 0.42], 7.5, [0.09, 0.67, 0], [0.09, 0.88, 0], [-0.5, 2.1, -0.6, 0.6, -0.4, 0.8], 250],
	["shin_r", "thigh_r", "capsule", [0.05, 0.40], 3.3, [0.09, 0.26, 0], [0.09, 0.46, 0], [-2.3, 0.0, 0, 0, 0, 0], 250],
	["foot_r", "shin_r", "box", [0.09, 0.06, 0.24], 0.9, [0.09, 0.03, -0.05], [0.09, 0.07, 0], [-0.7, 0.5, 0, 0, -0.35, 0.35], 150],
	["thigh_l", "pelvis", "capsule", [0.065, 0.42], 7.5, [-0.09, 0.67, 0], [-0.09, 0.88, 0], [-0.5, 2.1, -0.6, 0.6, -0.8, 0.4], 250],
	["shin_l", "thigh_l", "capsule", [0.05, 0.40], 3.3, [-0.09, 0.26, 0], [-0.09, 0.46, 0], [-2.3, 0.0, 0, 0, 0, 0], 250],
	["foot_l", "shin_l", "box", [0.09, 0.06, 0.24], 0.9, [-0.09, 0.03, -0.05], [-0.09, 0.07, 0], [-0.7, 0.5, 0, 0, -0.35, 0.35], 150],
]
const NAMES := ["pelvis", "abdomen", "chest", "head", "upper_arm_r", "forearm_r", "hand_r", "upper_arm_l", "forearm_l",
	"hand_l", "thigh_r", "shin_r", "foot_r", "thigh_l", "shin_l", "foot_l"]
## M43 (12-19): the hands' fingers (the user's design, 12-16): five a hand, one bend joint each. Given for the right
## hand, in the hand's frame at rest (its centre at the origin, its palm towards -x, the body's side); the left hand
## is the mirror. Four fingers hang from the hand's lower edge, the thumb from its palm side, a little higher.
## Each bends about the hand's z axis: a finger curls towards the palm (-z angle on the right), the thumb towards
## the fingers (+z angle on the right), so the two close on what is between them. They touch the world only
## (not her own body), and what they touch is numbers for her controllers ([[body-touch-numbers-only]]).
## name, centre, joint point, length, radius, mass kg, [lo, hi] of the bend (right hand), strength N·m
const FINGERS := [
	["index", [0.005, -0.12, -0.03], [0.005, -0.08, -0.03], 0.08, 0.009, 0.02, [-1.4, 0.8], 1.5],
	["middle", [0.005, -0.12, -0.01], [0.005, -0.08, -0.01], 0.08, 0.009, 0.02, [-1.4, 0.8], 1.5],
	["ring", [0.005, -0.12, 0.01], [0.005, -0.08, 0.01], 0.08, 0.009, 0.02, [-1.4, 0.8], 1.5],
	["little", [0.005, -0.115, 0.03], [0.005, -0.08, 0.03], 0.07, 0.008, 0.015, [-1.4, 0.8], 1.2],
	["thumb", [-0.04, -0.095, 0.0], [-0.04, -0.06, 0.0], 0.07, 0.01, 0.025, [-0.8, 1.4], 2.0],
]
const FINGER_NAMES := ["index", "middle", "ring", "little", "thumb"]
const SERVO := 14.0  # 1/s: how fast a joint closes its error
const MAX_SPEED := 14.0  # rad/s

## The controllers' numbers. Practice and, later, her own controllers may change them.
var gait := {"step": 0.32, "early": 0.5, "hip": 0.42, "hip_late": 0.1, "knee": -1.0, "ankle": 0.25, "cd": 0.55,
	"cv": 0.25, "cd_side": 0.6, "cv_side": 0.2, "width": 0.05, "lean": 0.06, "stance_knee": -0.08, "stance_ankle": 0.0, "turn": 1.0, "slow": 0.3, "stop_cd": 0.8,
	"stop_cv": 0.5, "pace": 1.1, "k_pace": 0.1,
	"torso_kp": 900.0, "torso_kd": 80.0}
## The support: an upright torque on the pelvis, limited. It is a help, and how much of it was used is counted.
var support := 40.0  # N·m while standing and walking
var support_used := 0.0  # N·m·s since the last reading
var walk_limit := 400.0  # N·m: walking, the upright help may reach this (a hand on her shoulder)
var lift_limit := 400.0
var lead = null  # Vector2: the point she is led towards while walking
var lead_kp := 600.0
var lead_kd := 120.0
var lead_limit := 600.0  # N  # N: walking, the most the hand lifts

## M43 (12-19): her learned feedback, on top of the gait: a linear map from 10 numbers she feels (how far and fast
## the balance is off the stance foot, the step's phase, the pelvis's tilt and its turning) to 7 small corrections
## (hips, knees, ankles, lean), each at most 0.3 rad. Empty: none. The practice tunes it (spine/walk.py).
const POLICY_IN := 10
const POLICY_OUT := 7
var policy := []

var parts := {}  # name -> RigidBody3D
var joints := {}  # child name -> Generic6DOFJoint3D
var targets := {}  # child name -> Vector3 (joint angles)
var torque_mode := {}  # child name -> true when the controller drives the joint by torque, not by motor
var limits := {}
var strength := {}
var parent_of := {}

var mode := "stand"  # stand, walk, sit, lie, limp, get_up, crouch
var heading := 0.0  # radians; 0 faces -Z
var goal = null  # Vector2 while walking
var swing := "r"
var phase_time := 0.0
var t := 0.0
var fallen := false
var transition := 0.0  # seconds into sit, lie or get up
var seat_height := 0.0
var contacts := {}  # part -> {force, slip}: the fast layer, for the controllers only
var reach_target = null  # Vector3 for the right hand
var peak_impulse := 0.0
var debug := false
var walk_began := 0.0
var walk_help := 0.0
var steps := 0
var closest := INF
var closest_at := 0.0
var seat_at = null  # Vector3: the middle of the seat she is sitting on
var gesture_kind := ""
var gesture_time := 0.0
var starting := 0.0
var waiting := false  # a walk asked for while she is still settling
var ending := ""  # arrive, blocked or stop: she is slowing down to stand
var end_numbers := {}
var ending_time := 0.0
var settling := 0.0  # seconds of firmer help after getting up


func build(at: Vector3, yaw: float) -> void:
	heading = yaw
	var frame := Transform3D(Basis(Vector3.UP, yaw), at)
	for p in PARTS:
		var b := RigidBody3D.new()
		b.name = p[0]
		b.mass = p[4]
		b.collision_layer = 2
		b.collision_mask = 1
		b.contact_monitor = true
		b.max_contacts_reported = 4
		b.can_sleep = false
		var material := PhysicsMaterial.new()
		material.friction = 1.0 if p[0].begins_with("foot") else 0.7
		b.physics_material_override = material
		var shape := CollisionShape3D.new()
		match p[2]:
			"box":
				var s := BoxShape3D.new()
				s.size = Vector3(p[3][0], p[3][1], p[3][2])
				shape.shape = s
			"sphere":
				var s := SphereShape3D.new()
				s.radius = p[3][0]
				shape.shape = s
			"capsule":
				var s := CapsuleShape3D.new()
				s.radius = p[3][0]
				s.height = p[3][1]
				shape.shape = s
		b.add_child(shape)
		add_child(b)
		b.global_transform = frame * Transform3D(Basis.IDENTITY, Vector3(p[5][0], p[5][1], p[5][2]))
		parts[p[0]] = b
		targets[p[0]] = Vector3.ZERO
		strength[p[0]] = float(p[8])
		if p[1] == "":
			continue
		parent_of[p[0]] = p[1]
		limits[p[0]] = p[7]
		var j := Generic6DOFJoint3D.new()
		add_child(j)
		j.global_transform = frame * Transform3D(Basis.IDENTITY, Vector3(p[6][0], p[6][1], p[6][2]))
		j.node_a = parts[p[1]].get_path()
		j.node_b = b.get_path()
		var lim: Array = p[7]
		for axis in 3:
			var lo: float = lim[axis * 2]
			var hi: float = lim[axis * 2 + 1]
			# the joint measures its angles the other way round (the parent against the child)
			_param(j, axis, Generic6DOFJoint3D.PARAM_ANGULAR_LOWER_LIMIT, -hi)
			_param(j, axis, Generic6DOFJoint3D.PARAM_ANGULAR_UPPER_LIMIT, -lo)
			_flag(j, axis, Generic6DOFJoint3D.FLAG_ENABLE_ANGULAR_LIMIT, true)
			_flag(j, axis, Generic6DOFJoint3D.FLAG_ENABLE_MOTOR, hi > lo)
			_param(j, axis, Generic6DOFJoint3D.PARAM_ANGULAR_DRIVE_TORQUE_LIMIT, float(p[8]))
		joints[p[0]] = j
	if not OS.has_environment("AETHER_NO_FINGERS"):  # for comparing with the body before the hands
		for side in ["r", "l"]:
			_build_fingers(side)


## Five fingers on one hand, each a small capsule on a bend joint (the hand's z axis), built at the hand's place now.
func _build_fingers(side: String) -> void:
	var hand: RigidBody3D = parts["hand_" + side]
	var m := 1.0 if side == "r" else -1.0
	for f in FINGERS:
		var name: String = "%s_%s" % [f[0], side]
		var b := RigidBody3D.new()
		b.name = name
		b.mass = f[5]
		b.collision_layer = 2
		b.collision_mask = 1
		b.contact_monitor = true
		b.max_contacts_reported = 4
		b.can_sleep = false
		var material := PhysicsMaterial.new()
		material.friction = 1.0
		b.physics_material_override = material
		var shape := CollisionShape3D.new()
		var cap := CapsuleShape3D.new()
		cap.radius = f[4]
		cap.height = f[3]
		shape.shape = cap
		b.add_child(shape)
		var c: Array = f[1]
		var at: Array = f[2]
		b.transform = global_transform.affine_inverse() * hand.global_transform \
			* Transform3D(Basis.IDENTITY, Vector3(c[0] * m, c[1], c[2]))  # 12-19: placed before it joins the world
		add_child(b)
		parts[name] = b
		targets[name] = Vector3.ZERO
		strength[name] = float(f[7])
		parent_of[name] = hand.name
		var bend: Array = f[6]
		# the left hand's bend is the mirror: its angles turn the other way
		var lim := [0.0, 0.0, 0.0, 0.0, bend[0], bend[1]] if side == "r" else [0.0, 0.0, 0.0, 0.0, -bend[1], -bend[0]]
		limits[name] = lim
		var j := Generic6DOFJoint3D.new()
		add_child(j)
		j.global_transform = hand.global_transform * Transform3D(Basis.IDENTITY, Vector3(at[0] * m, at[1], at[2]))
		j.node_a = hand.get_path()
		j.node_b = b.get_path()
		for axis in 3:
			var lo: float = lim[axis * 2]
			var hi: float = lim[axis * 2 + 1]
			_param(j, axis, Generic6DOFJoint3D.PARAM_ANGULAR_LOWER_LIMIT, -hi)
			_param(j, axis, Generic6DOFJoint3D.PARAM_ANGULAR_UPPER_LIMIT, -lo)
			_flag(j, axis, Generic6DOFJoint3D.FLAG_ENABLE_ANGULAR_LIMIT, true)
			_flag(j, axis, Generic6DOFJoint3D.FLAG_ENABLE_MOTOR, hi > lo)
			_param(j, axis, Generic6DOFJoint3D.PARAM_ANGULAR_DRIVE_TORQUE_LIMIT, float(f[7]))
		joints[name] = j


## A hand alone, for grasp practice (tools/grasp_try.gd): the hand held still by whatever moves it (kinematic), with
## its five fingers. Nothing else of the body is built; the physics tick only reads touch and turns the fingers.
func build_hand(at: Transform3D, side: String = "r") -> void:
	mode = "hand"
	var b := RigidBody3D.new()
	b.name = "hand_" + side
	b.mass = 0.35
	b.collision_layer = 2
	b.collision_mask = 1
	b.contact_monitor = true
	b.max_contacts_reported = 4
	b.freeze = true
	b.freeze_mode = RigidBody3D.FREEZE_MODE_KINEMATIC
	var shape := CollisionShape3D.new()
	var box := BoxShape3D.new()
	box.size = Vector3(0.04, 0.16, 0.08)
	shape.shape = box
	b.add_child(shape)
	# 12-19: placed before it joins the world. Added first, it stood a moment at the origin, inside a thing on the
	# ground there, and flung it away (the ball 6 mm off the middle, every time)
	b.transform = global_transform.affine_inverse() * at
	add_child(b)
	parts[b.name] = b
	_build_fingers(side)


## Grasp mode (the user's design): the four fingers move as one, the thumb on its own. Each is a share of its range:
## -1 wide open, 0 straight, 1 closed fully. ``squeeze`` (0..1) is the share of the fingers' strength used.
func grip(side: String, fingers: float, thumb: float, squeeze: float = 1.0) -> void:
	var m := 1.0 if side == "r" else -1.0
	for f in FINGERS:
		var name: String = "%s_%s" % [f[0], side]
		var share: float = thumb if f[0] == "thumb" else fingers
		var bend: Array = f[6]
		# closing is towards the far end of the range from the opening side
		var angle: float
		if f[0] == "thumb":
			angle = share * (bend[1] if share > 0 else -bend[0])
		else:
			angle = -share * (-bend[0] if share > 0 else bend[1])
		targets[name] = Vector3(0, 0, angle * m)
		for axis in 3:
			_param(joints[name], axis, Generic6DOFJoint3D.PARAM_ANGULAR_DRIVE_TORQUE_LIMIT, float(f[7]) * clampf(squeeze, 0.0, 1.0))


## Normal mode: each finger on its own, five shares (index, middle, ring, little, thumb) from 0 straight to 1 closed.
func finger_shares(side: String, shares: Array) -> void:
	var m := 1.0 if side == "r" else -1.0
	for i in mini(shares.size(), FINGERS.size()):
		var f: Array = FINGERS[i]
		var share := clampf(float(shares[i]), 0.0, 1.0)
		var bend: Array = f[6]
		var angle: float = share * bend[1] if f[0] == "thumb" else share * bend[0]
		targets["%s_%s" % [f[0], side]] = Vector3(0, 0, angle * m)


## What each finger of a hand touches now: the count of contacts and the rough force (numbers, for controllers).
func finger_touch(side: String) -> Dictionary:
	var out := {}
	for f in FINGER_NAMES:
		var c: Dictionary = contacts.get("%s_%s" % [f, side], {})
		out[f] = [1 if c.get("touch", false) else 0, snappedf(float(c.get("force", 0.0)), 0.1)]
	return out


static func _param(j: Generic6DOFJoint3D, axis: int, param: int, value: float) -> void:
	match axis:
		0: j.set_param_x(param, value)
		1: j.set_param_y(param, value)
		2: j.set_param_z(param, value)


static func _flag(j: Generic6DOFJoint3D, axis: int, flag: int, value: bool) -> void:
	match axis:
		0: j.set_flag_x(flag, value)
		1: j.set_flag_y(flag, value)
		2: j.set_flag_z(flag, value)


static func rotvec(q: Quaternion) -> Vector3:
	if q.w < 0.0:
		q = -q
	var s := sqrt(maxf(0.0, 1.0 - q.w * q.w))
	if s < 1e-6:
		return Vector3(q.x, q.y, q.z) * 2.0
	return Vector3(q.x, q.y, q.z) / s * 2.0 * acos(clampf(q.w, -1.0, 1.0))


func _q(name: String) -> Quaternion:
	return parts[name].global_basis.get_rotation_quaternion()


## The angles of a joint now: the fast layer of proprioception.
func angles(name: String) -> Vector3:
	var rel := _q(parent_of[name]).inverse() * _q(name)
	return rel.get_euler(EULER_ORDER_XYZ)


func com() -> Vector3:
	var total := 0.0
	var sum := Vector3.ZERO
	for n in parts:
		sum += parts[n].global_position * parts[n].mass
		total += parts[n].mass
	return sum / total


func com_velocity() -> Vector3:
	var total := 0.0
	var sum := Vector3.ZERO
	for n in parts:
		sum += parts[n].linear_velocity * parts[n].mass
		total += parts[n].mass
	return sum / total


func where() -> Vector2:
	var p: Vector3 = parts["pelvis"].global_position
	return Vector2(p.x, p.z)


func _forward() -> Vector3:
	return Vector3(-sin(heading), 0, -cos(heading))


func _right() -> Vector3:
	return Vector3(cos(heading), 0, -sin(heading))


# ---------------------------------------------------------------------- commands

func walk_to(to: Vector2) -> void:
	if fallen:
		return
	closest = INF
	closest_at = t
	ending = ""
	if mode != "walk":
		walk_began = t
		walk_help = 0.0
		steps = 0
		waiting = true  # she sets off once she stands still
		lead = null
	goal = to
	mode = "walk"
	phase_time = 0.0
	starting = 0.0


func stop() -> void:
	goal = null
	if mode == "walk" and ending == "":
		_end("stop", {})


func _end(kind: String, numbers: Dictionary) -> void:
	ending = kind
	end_numbers = numbers
	ending_time = 0.0


func _finish() -> void:
	lead = null
	var kind := ending
	ending = ""
	goal = null
	mode = "stand"
	starting = 0.0
	settling = 1.5
	if kind == "arrive":
		arrived.emit(end_numbers)
	elif kind == "blocked":
		blocked.emit(end_numbers)


func sit(height: float, seat = null) -> void:
	seat_height = height
	seat_at = seat
	if seat != null:  # face away from the seat, the way she came
		var p: Vector3 = parts["pelvis"].global_position - seat
		if Vector2(p.x, p.z).length() > 0.05:
			heading = atan2(-p.x, -p.z)
	mode = "sit"
	transition = 0.0
	goal = null


func lie() -> void:
	mode = "lie"
	transition = 0.0
	goal = null


func get_up() -> void:
	mode = "get_up"
	transition = 0.0
	seat_at = null
	# up facing the way her body lies now, not the way she last walked
	var f: Vector3 = -parts["pelvis"].global_basis.z
	if Vector2(f.x, f.z).length() > 0.3:
		heading = atan2(-f.x, -f.z)


## A short movement of the right arm while she stands: reaching for something, or a throw's swing. The
## outcome is the rules' (M49's arm); this only moves the arm.
func gesture(kind: String) -> void:
	gesture_kind = kind
	gesture_time = 0.0


## The pose, for drawing and for the record: each part's position and rotation, rounded.
func pose() -> Array:
	var out := []
	for n in NAMES:
		var tr: Transform3D = parts[n].global_transform
		var q := tr.basis.get_rotation_quaternion()
		out.append([snappedf(tr.origin.x, 0.001), snappedf(tr.origin.y, 0.001), snappedf(tr.origin.z, 0.001),
			snappedf(q.x, 0.001), snappedf(q.y, 0.001), snappedf(q.z, 0.001), snappedf(q.w, 0.001)])
	return out


# ---------------------------------------------------------------------- every physics tick

func _physics_process(delta: float) -> void:
	if parts.is_empty():
		return
	t += delta
	_read_contacts()
	match mode:
		"stand":
			_stand(delta)
		"walk":
			if waiting:
				_stand(delta)
				if settling <= 0.0 and com_velocity().length() < 0.15:
					waiting = false
					# the first step is the foot further behind
					var to_goal: Vector2 = goal - where()
					var ahead := Vector3(-sin(atan2(-to_goal.x, -to_goal.y)), 0, -cos(atan2(-to_goal.x, -to_goal.y)))
					var r: float = parts["foot_r"].global_position.dot(ahead)
					var l: float = parts["foot_l"].global_position.dot(ahead)
					swing = "r" if r < l else "l"
					phase_time = 0.0
			else:
				_walk(delta)
		"sit":
			_sit(delta)
		"lie":
			_lie(delta)
		"get_up":
			_get_up(delta)
		"limp":
			_limp()
	if mode in ["stand", "walk"] and not fallen:
		var up: Vector3 = parts["pelvis"].global_basis.y
		if parts["pelvis"].global_position.y - _ground_under() < 0.55 or up.angle_to(Vector3.UP) > 1.0:
			_fall()
	_servo()


func _ground_under() -> float:
	var lo := INF
	for n in ["foot_r", "foot_l"]:
		lo = minf(lo, parts[n].global_position.y - 0.03)
	return lo


func _read_contacts() -> void:
	for n in parts:
		var b: RigidBody3D = parts[n]
		var state := PhysicsServer3D.body_get_direct_state(b.get_rid())
		var force := 0.0
		var slip := 0.0
		for i in state.get_contact_count():
			force += state.get_contact_impulse(i).length() / maxf(state.step, 1e-6)
			slip = maxf(slip, Vector2(b.linear_velocity.x, b.linear_velocity.z).length())
		# Jolt's reported impulses are far below the weight they carry, so "touching" is the count, and the
		# force is kept only as a rough number
		contacts[n] = {"touch": state.get_contact_count() > 0, "force": force, "slip": slip if force > 0.0 else 0.0}
		if mode in ["limp"] and force * state.step > peak_impulse:
			peak_impulse = force * state.step


func _fall() -> void:
	if debug:
		var pv: Vector3 = parts["pelvis"].global_position
		var fr: Vector3 = parts["foot_r"].global_position - pv
		var fl: Vector3 = parts["foot_l"].global_position - pv
		print("FALL in %s, settling %.2f, feet r (%.2f %.2f) l (%.2f %.2f) along heading; com-feet %s v %s" % [mode,
			settling, fr.dot(_right()), fr.dot(_forward()), fl.dot(_right()), fl.dot(_forward()),
			com() - (parts["foot_r"].global_position + parts["foot_l"].global_position) / 2.0, com_velocity()])
	fallen = true
	goal = null
	mode = "limp"
	peak_impulse = 0.0
	var p: Vector3 = parts["pelvis"].global_position
	fell.emit({"at": [snappedf(p.x, 0.01), snappedf(p.z, 0.01)], "t": snappedf(t, 0.01)})


## Each joint's motor turns it towards its target at a speed in proportion to the error, up to its
## strength. Joints a controller drives by torque this tick are left free.
func _servo() -> void:
	for n in joints:
		var j: Generic6DOFJoint3D = joints[n]
		var lim: Array = limits[n]
		var want: Vector3 = targets[n]
		want = Vector3(clampf(want.x, lim[0], lim[1]), clampf(want.y, lim[2], lim[3]), clampf(want.z, lim[4], lim[5]))
		var rel := _q(parent_of[n]).inverse() * _q(n)
		var goal_q := Quaternion.from_euler(want)
		var err := rotvec(goal_q * rel.inverse())
		var w := err * SERVO
		if w.length() > MAX_SPEED:
			w = w.normalized() * MAX_SPEED
		var free: bool = torque_mode.get(n, false)
		for axis in 3:
			if lim[axis * 2 + 1] <= lim[axis * 2]:
				continue
			_flag(j, axis, Generic6DOFJoint3D.FLAG_ENABLE_MOTOR, not free)
			_param(j, axis, Generic6DOFJoint3D.PARAM_ANGULAR_MOTOR_TARGET_VELOCITY, -w[axis])


func _set_strength(scale: float) -> void:
	for n in joints:
		for axis in 3:
			_param(joints[n], axis, Generic6DOFJoint3D.PARAM_ANGULAR_DRIVE_TORQUE_LIMIT, strength[n] * scale)


func _rest_targets() -> void:
	for n in targets:
		targets[n] = Vector3.ZERO
	targets["forearm_r"] = Vector3(0.15, 0, 0)
	targets["forearm_l"] = Vector3(0.15, 0, 0)


## The upright help on the pelvis, limited to `limit` N·m; it also turns her to `yaw`. Walking it is the
## stance hip's target too (with the gait's own gains); otherwise it is gentler. Either way it damps the
## turning of the whole trunk: damping the light pelvis alone makes it shake.
func _support(yaw: float, pitch: float, limit: float, delta: float, gentle: bool = false) -> Vector3:
	var pelvis: RigidBody3D = parts["pelvis"]
	var want := Quaternion(Vector3.UP, yaw) * Quaternion(Vector3.RIGHT, -pitch)
	var err := rotvec(want * _q("pelvis").inverse())
	var tau: Vector3
	var w := Vector3.ZERO
	var m := 0.0
	for n in ["pelvis", "abdomen", "chest"]:
		w += parts[n].angular_velocity * parts[n].mass
		m += parts[n].mass
	w /= m
	if gentle:
		tau = err * 500.0 - w * 40.0
	else:
		tau = err * float(gait["torso_kp"]) - w * float(gait["torso_kd"])
	if limit >= 0.0 and limit <= support and err.length() < 0.12:
		return Vector3.ZERO  # standing well: no help
	return tau.limit_length(limit) if limit >= 0.0 else tau


func _stand(delta: float, ahead: float = 0.0) -> void:
	_rest_targets()
	torque_mode.clear()
	var c := com()
	var v := com_velocity()
	var feet: Vector3 = (parts["foot_r"].global_position + parts["foot_l"].global_position) / 2.0 + _forward() * -0.03
	var d := c - feet
	var sag := d.dot(_forward()) - ahead
	var lat := d.dot(_right())
	var vs := v.dot(_forward())
	var vl := v.dot(_right())
	# Forwards and back the ankles lean the body over the feet. Sideways the feet are too narrow for that:
	# both hips swing the legs together (a parallelogram), which moves the pelvis across over the feet, and
	# the ankles keep the feet flat.
	var ankle := -(sag * 4.0 + vs * 0.8)
	var shift := clampf(lat * 2.5 + vl * 0.7, -0.3, 0.3)
	targets["thigh_r"] = Vector3(0, 0, 0.03 + shift)
	targets["thigh_l"] = Vector3(0, 0, -0.03 + shift)
	targets["foot_r"] = Vector3(ankle, 0, -0.03 - shift)
	targets["foot_l"] = Vector3(ankle, 0, 0.03 - shift)
	targets["shin_r"] = Vector3(-0.05, 0, 0)
	targets["shin_l"] = Vector3(-0.05, 0, 0)
	if gesture_kind != "":
		gesture_time += delta
		var k := gesture_time
		if gesture_kind == "reach":
			var out := sin(clampf(k / 1.2, 0.0, 1.0) * PI)
			targets["upper_arm_r"] = Vector3(0.9 * out, 0, 0.1 * out)
			targets["forearm_r"] = Vector3(0.15 + 0.5 * out, 0, 0)
			targets["abdomen"] = Vector3(-0.3 * out, 0, 0)
		else:  # throw: back, then over
			var a := -0.8 if k < 0.4 else (2.4 if k < 0.8 else 0.0)
			targets["upper_arm_r"] = Vector3(a, 0, 0.2)
			targets["forearm_r"] = Vector3(0.6 if k < 0.4 else 0.1, 0, 0)
		if k > 1.2:
			gesture_kind = ""
	var limit := support
	if settling > 0.0:
		settling -= delta
		limit = support + 160.0 * settling  # fading back to the usual
	var tau := _support(heading, 0.0, limit, delta, true)
	if debug and settling > 0.0 and fmod(t, 0.1) < delta:
		print("  settle %.2f lat %.3f vl %.3f sag %.3f roll r %.2f l %.2f tau %.1f yaw err %.2f" % [settling, lat, vl, sag,
			angles("foot_r").z, angles("foot_l").z, tau.length(), wrapf(atan2(-(-parts["pelvis"].global_basis.z).x, -(-parts["pelvis"].global_basis.z).z) - heading, -PI, PI)])
	parts["pelvis"].apply_torque(tau)
	support_used += tau.length() * delta


func _ankle(side: String) -> Vector3:
	return parts["shin_" + side].global_transform * Vector3(0, -0.20, 0)


func _walk(delta: float) -> void:
	var here := where()
	var to_goal: Vector2 = (goal - here) if goal != null else Vector2.ZERO
	var left := to_goal.length()
	if ending == "":
		var numbers := {"seconds": snappedf(t - walk_began, 0.01), "steps": steps, "help_nms": snappedf(walk_help, 0.1)}
		var facing_it := cos(atan2(-to_goal.x, -to_goal.y) - heading) > 0.85
		if left < 0.5:
			_end("arrive", numbers)
		elif left < closest - 0.1 or not facing_it:  # turning towards it counts as getting on
			closest = minf(closest, left) if facing_it else INF
			closest_at = t
		elif t - closest_at > 3.0:  # facing it, and no nearer for three seconds
			numbers["short_by"] = snappedf(left, 0.01)
			_end("arrive" if left < 1.6 else "blocked", numbers)
	if ending != "":
		# stopping: steps on the spot until she is slow enough to stand
		ending_time += delta
		var under: Vector3 = com() - (parts["foot_r"].global_position + parts["foot_l"].global_position) / 2.0
		var feet_under := Vector2(under.x, under.z).length() < 0.12
		var feet_apart: float = (parts["foot_r"].global_position - parts["foot_l"].global_position).length()
		if (com_velocity().length() < 0.2 and feet_under and feet_apart < 0.35 and phase_time < 0.05) or ending_time > 6.0:
			_finish()
			return
	var c := com()
	var v := com_velocity()
	# set off: lean forward over the feet until she is moving, then step (not when the goal is behind her)
	if ending == "" and starting < 0.6 and v.dot(_forward()) < 0.25 and cos(atan2(-to_goal.x, -to_goal.y) - heading) > 0.7:
		starting += delta
		_stand(delta, 0.10)
		return
	starting = 1.0
	# turn towards the goal, not too fast
	var align := 0.0
	if ending == "":
		var want := atan2(-to_goal.x, -to_goal.y)
		var off := wrapf(want - heading, -PI, PI)
		# facing away from the goal she walks on slowly round a curve, as people do
		align = maxf(cos(off), 0.4)
		heading += clampf(off, -float(gait["turn"]) * delta, float(gait["turn"]) * delta)
	phase_time += delta
	var st := "l" if swing == "r" else "r"
	var landed: bool = phase_time > float(gait["step"]) * float(gait["early"]) and contacts["foot_" + swing]["touch"]
	if landed or phase_time > float(gait["step"]) * 1.5:
		swing = st
		st = "l" if swing == "r" else "r"
		phase_time = 0.0
		steps += 1
		if debug:
			var dc: Vector3 = com() - _ankle(st)
			print("  step %.2f swing %s sag %.2f lat %.2f v %.2f/%.2f pelvis y %.2f knee_st %.2f" % [t, swing,
				dc.dot(_forward()), dc.dot(_right()), v.dot(_forward()), v.dot(_right()),
				parts["pelvis"].global_position.y, angles("shin_" + st).x])
	var early: bool = phase_time < float(gait["step"]) * float(gait["early"])
	var d := c - _ankle(st)
	var sag := d.dot(_forward())
	var lat := d.dot(_right())
	var vs := v.dot(_forward())
	var vl := v.dot(_right())
	var side := 1.0 if swing == "r" else -1.0
	var fix := _policy(sag, lat, vs, vl, side)
	_rest_targets()
	# the swing leg: lift, then reach to where the balance needs the foot (SIMBICON's feedback)
	var cd: float = gait["stop_cd"] if ending != "" else gait["cd"]  # stopping has its own feedback
	var cv: float = gait["stop_cv"] if ending != "" else gait["cv"]
	var hip_x: float = (float(gait["hip"]) * align if early else gait["hip_late"]) + cd * sag + cv * vs + fix[0]
	var hip_z: float = side * float(gait["width"]) + gait["cd_side"] * lat + gait["cv_side"] * vl + side * fix[1]
	targets["shin_" + swing] = Vector3((gait["knee"] if early else -0.05) + fix[2], 0, 0)
	targets["foot_" + swing] = Vector3((gait["ankle"] if early else 0.15) + fix[3], 0, 0)
	targets["shin_" + st] = Vector3(float(gait["stance_knee"]) + fix[4], 0, 0)
	targets["foot_" + st] = Vector3(float(gait["stance_ankle"]) + fix[5], 0, 0)
	# arms swing against the legs
	targets["upper_arm_" + swing] = Vector3(-0.25, 0, 0)
	targets["upper_arm_" + st] = Vector3(0.25, 0, 0)
	# Both hips by torque. The swing hip aims the thigh in the heading's frame; the stance hip takes what is
	# left to hold the pelvis upright: tau_stance = -tau_pelvis - tau_swing, so the pelvis gets tau_pelvis.
	torque_mode.clear()
	torque_mode["thigh_" + swing] = true
	torque_mode["thigh_" + st] = true
	var pelvis: RigidBody3D = parts["pelvis"]
	var thigh_sw: RigidBody3D = parts["thigh_" + swing]
	var thigh_st: RigidBody3D = parts["thigh_" + st]
	var aim := Quaternion(Vector3.UP, heading) * Quaternion.from_euler(Vector3(hip_x, 0, hip_z))
	var tau_sw := (rotvec(aim * _q("thigh_" + swing).inverse()) * 300.0 - thigh_sw.angular_velocity * 30.0).limit_length(strength["thigh_" + swing])
	# speed is kept by leaning: forward when slower than her pace, back when faster (and back to stop)
	var pace: float = float(gait["pace"]) * align if ending == "" else 0.0
	var lean: float = float(gait["lean"]) * align + align * clampf(float(gait["k_pace"]) * (pace - vs), -0.25, 0.25) + fix[6]
	var tau_pelvis := _support(heading, lean, -1.0, delta)
	var tau_st := (-tau_pelvis - tau_sw).limit_length(strength["thigh_" + st])
	thigh_sw.apply_torque(tau_sw)
	thigh_st.apply_torque(tau_st)
	pelvis.apply_torque(-tau_sw - tau_st)
	# walking she has a hand on her shoulder: it holds her upright, at walking height, and leads her along
	var rest := (tau_pelvis + tau_sw + tau_st).limit_length(walk_limit)
	var lift := clampf((0.9 - (pelvis.global_position.y - _ground_under())) * 2000.0 - pelvis.linear_velocity.y * 200.0, 0.0, lift_limit)
	pelvis.apply_central_force(Vector3.UP * lift)
	walk_help += lift * 0.1 * delta
	support_used += lift * 0.1 * delta
	# a point moves towards the goal (the way she faces, until she faces it) at her pace; the pelvis is drawn to it
	var p2 := Vector2(pelvis.global_position.x, pelvis.global_position.z)
	if lead == null:
		lead = p2
	if ending == "" and goal != null:
		var to_lead: Vector2 = goal - lead
		var f := _forward()
		if cos(atan2(-to_lead.x, -to_lead.y) - heading) < 0.9:
			to_lead = Vector2(f.x, f.z)
		lead += to_lead.limit_length(float(gait["pace"]) * align * delta)
		if (lead - p2).length() > 0.5:  # never far ahead of her
			lead = p2 + (lead - p2).limit_length(0.5)
	var pull: Vector2 = (lead - p2) * lead_kp - Vector2(pelvis.linear_velocity.x, pelvis.linear_velocity.z) * lead_kd
	pull = pull.limit_length(lead_limit)
	pelvis.apply_central_force(Vector3(pull.x, 0, pull.y))
	walk_help += pull.length() * 0.1 * delta
	support_used += pull.length() * 0.1 * delta
	pelvis.apply_torque(rest)
	support_used += rest.length() * delta
	walk_help += rest.length() * delta


## The learned corrections for this tick (zeros without a policy). Sideways numbers are mirrored by the swinging
## side, so one map serves both legs.
func _policy(sag: float, lat: float, vs: float, vl: float, side: float) -> Array:
	var out := [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
	if policy.size() != POLICY_IN * POLICY_OUT:
		return out
	var pelvis: RigidBody3D = parts["pelvis"]
	var up: Vector3 = pelvis.global_basis.y
	var w: Vector3 = pelvis.angular_velocity
	var f := [sag, lat * side, vs, vl * side, phase_time / maxf(float(gait["step"]), 0.05),
		up.dot(_forward()), up.dot(_right()) * side, w.dot(_right()), w.dot(_forward()) * side, 1.0]
	for o in POLICY_OUT:
		var sum := 0.0
		for i in POLICY_IN:
			sum += float(policy[o * POLICY_IN + i]) * f[i]
		out[o] = clampf(sum, -0.3, 0.3)
	return out


func _limp() -> void:
	_set_strength(0.12)
	torque_mode.clear()
	_rest_targets()


func _sit(delta: float) -> void:
	transition += delta
	torque_mode.clear()
	var k := clampf(transition / 1.5, 0.0, 1.0)
	_rest_targets()
	var hip := 1.5 * k
	targets["thigh_r"] = Vector3(hip, 0, 0.05)
	targets["thigh_l"] = Vector3(hip, 0, -0.05)
	targets["shin_r"] = Vector3(-1.5 * k, 0, 0)
	targets["shin_l"] = Vector3(-1.5 * k, 0, 0)
	targets["abdomen"] = Vector3(-0.1 * k, 0, 0)
	var pelvis: RigidBody3D = parts["pelvis"]
	var tau := _support(heading, 0.0, 400.0, delta, true)
	pelvis.apply_torque(tau)
	support_used += tau.length() * delta
	# the help puts her on the seat: towards it, and down onto it slowly
	var ground: float = (seat_at.y if seat_at != null else _ground_under()) + seat_height
	var to: Vector3 = seat_at if seat_at != null else pelvis.global_position
	var want := Vector3(to.x, ground + 0.10 + (0.85 * (1.0 - k)), to.z)
	var push := (want - pelvis.global_position) * Vector3(600, 1500, 600) - pelvis.linear_velocity * 120.0
	push.y = maxf(push.y, -200.0)
	pelvis.apply_central_force(push.limit_length(700.0))
	support_used += push.limit_length(700.0).length() * 0.1 * delta


func _lie(delta: float) -> void:
	transition += delta
	torque_mode.clear()
	_rest_targets()
	if transition < 1.5:
		var k := transition / 1.5
		targets["thigh_r"] = Vector3(1.4 * k, 0, 0)
		targets["thigh_l"] = Vector3(1.4 * k, 0, 0)
		targets["shin_r"] = Vector3(-1.6 * k, 0, 0)
		targets["shin_l"] = Vector3(-1.6 * k, 0, 0)
		var tau := _support(heading, 0.0, 300.0, delta, true)
		parts["pelvis"].apply_torque(tau)
	else:
		_set_strength(0.3)


func _get_up(delta: float) -> void:
	transition += delta
	_set_strength(1.0)
	torque_mode.clear()
	_rest_targets()
	var pelvis: RigidBody3D = parts["pelvis"]
	var k := clampf(transition / 2.5, 0.0, 1.0)
	# crouched with the knees under her, then up; the support lifts and rights her
	var bend := 1.4 * (1.0 - k)
	targets["thigh_r"] = Vector3(bend, 0, 0)
	targets["thigh_l"] = Vector3(bend, 0, 0)
	targets["shin_r"] = Vector3(-bend * 1.4, 0, 0)
	targets["shin_l"] = Vector3(-bend * 1.4, 0, 0)
	var tau := _support(heading, 0.0, 600.0, delta, true)
	pelvis.apply_torque(tau)
	var ground := _ground_under()
	var want := ground + 0.4 + 0.55 * k
	var lift := clampf((want - pelvis.global_position.y) * 2000.0 - pelvis.linear_velocity.y * 200.0, 0.0, 900.0)
	# and over the middle of her feet, so that she stands when the help lets go
	var feet: Vector3 = (parts["foot_r"].global_position + parts["foot_l"].global_position) / 2.0 + _forward() * -0.03
	var off := feet - pelvis.global_position
	var flat := Vector3(off.x, 0, off.z) * 900.0 - Vector3(pelvis.linear_velocity.x, 0, pelvis.linear_velocity.z) * 180.0
	pelvis.apply_central_force(Vector3(0, lift, 0) + flat.limit_length(350.0))
	# while the feet carry little, the help sets them under her, a hip's width apart
	if transition < 2.5:
		for side in ["r", "l"]:
			var foot: RigidBody3D = parts["foot_" + side]
			var spot: Vector3 = pelvis.global_position + _right() * (0.09 if side == "r" else -0.09) + _forward() * -0.05
			var move := Vector3(spot.x - foot.global_position.x, 0, spot.z - foot.global_position.z) * 500.0 \
				- Vector3(foot.linear_velocity.x, 0, foot.linear_velocity.z) * 40.0
			foot.apply_central_force(move.limit_length(150.0))
	support_used += (tau.length() + lift * 0.1) * delta
	var still: bool = com_velocity().length() < 0.15 and Vector2(off.x, off.z).length() < 0.06 \
		and pelvis.global_basis.y.angle_to(Vector3.UP) < 0.1
	if (transition > 2.8 and still) or transition > 6.0:
		if debug:
			var fr: Vector3 = parts["foot_r"].global_position - pelvis.global_position
			var fl: Vector3 = parts["foot_l"].global_position - pelvis.global_position
			var yr: float = wrapf(atan2(parts["foot_r"].global_basis.z.x, parts["foot_r"].global_basis.z.z) - heading, -PI, PI)
			print("UP after %.2f s, still %s, feet r (%.2f %.2f %.2f) l (%.2f %.2f %.2f), foot yaw r %.2f, pelvis tilt %.2f, knees %.2f %.2f" % [
				transition, still, fr.dot(_right()), fr.dot(_forward()), fr.y, fl.dot(_right()), fl.dot(_forward()), fl.y,
				yr, pelvis.global_basis.y.angle_to(Vector3.UP), angles("shin_r").x, angles("shin_l").x])
		fallen = false
		mode = "stand"
		settling = 1.5
