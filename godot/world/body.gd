extends RefCounted
## M49: her body's physics, small and exactly repeatable. The same code as src/aether/world/body.py; see there
## and docs/m49.md. Only + - * / and sqrt, with its own sine, cosine and random numbers, so that both give
## the same numbers to the last digit on every machine.

const G := 9.8
const DT := 0.01
const EVALS := 3
const STEP := 0.15


static func mix(world_seed: int, a: int, b: int, c: int) -> float:
	var x: int = (world_seed * 7919 + a * 104729 + b * 1299709 + c * 15485863) & 0xFFFFFFFF
	for i in 2:
		x ^= x >> 16
		x = (x * 0x45D9F3B) & 0xFFFFFFFF
	x ^= x >> 16
	return float(x) / 2147483648.0 - 1.0


static func sin_(x: float) -> float:
	var x2 := x * x
	return x * (1.0 - x2 / 6.0 * (1.0 - x2 / 20.0 * (1.0 - x2 / 42.0 * (1.0 - x2 / 72.0 * (1.0 - x2 / 110.0 * (
		1.0 - x2 / 156.0))))))


static func cos_(x: float) -> float:
	var x2 := x * x
	return 1.0 - x2 / 2.0 * (1.0 - x2 / 12.0 * (1.0 - x2 / 30.0 * (1.0 - x2 / 56.0 * (1.0 - x2 / 90.0 * (
		1.0 - x2 / 132.0)))))


static func clip(x: float, lo: float, hi: float) -> float:
	if x < lo:
		return lo
	if x > hi:
		return hi
	return x


static func r4(x: float) -> float:
	return floor(x * 10000.0 + 0.5) / 10000.0


static func defaults(spec: Dictionary) -> Dictionary:
	var params := {}
	for name in spec["params"]:
		params[name] = float(spec["params"][name][2])
	return params


static func throw(body: Dictionary, params: Dictionary, mass: float, grip: float, distance: float,
		world_seed: int, trial: int) -> Dictionary:
	var arm := float(body["arm"])
	var inertia := float(body["arm_inertia"]) + mass * arm * arm
	var alpha := float(body["shoulder_torque"]) / inertia
	var wanted := clip(float(params["gain"]) * sqrt(distance), 0.0, float(body["shoulder_speed"]))
	wanted *= 1.0 + 0.03 * mix(world_seed, trial, 1, 3)
	var release := float(params["release"]) + 0.05 * mix(world_seed, trial, 2, 3)
	var angle := float(params["wind"])
	var speed := 0.0
	var ticks := 0
	var peak := 0.0
	var slipped := false
	while true:
		ticks += 1
		if speed < wanted:
			speed = minf(wanted, speed + alpha * DT)
		angle += speed * DT
		var force := mass * (speed * speed * arm + G)
		if force > peak:
			peak = force
		if force > grip:
			slipped = true
			break
		if angle >= release or ticks >= 400:
			break
	var vx := arm * speed * cos_(angle)
	var vy := -arm * speed * sin_(angle)
	var x0 := arm * sin_(angle)
	var y0 := float(body["shoulder_height"]) + arm * cos_(angle)
	var flight := (vy + sqrt(vy * vy + 2.0 * G * y0)) / G
	var landed := x0 + vx * flight
	var down := vy - G * flight
	return {"distance": landed, "aside": landed * 0.03 * mix(world_seed, trial, 3, 3), "ticks": ticks,
		"release_angle": angle, "release_speed": arm * speed, "grip_peak": peak, "slipped": slipped,
		"landing_impulse": mass * sqrt(vx * vx + down * down), "score": -absf(landed - distance)}


static func balance(body: Dictionary, spec: Dictionary, params: Dictionary, wind: float, world_seed: int,
		trial: int) -> Dictionary:
	var h := float(body["centre_height"])
	var m := float(body["mass"])
	var limit := m * G * float(spec["half_foot"])
	var delay := int(spec["delay_ticks"])
	var total := int(float(spec["seconds"]) / DT)
	var kp := float(params["kp"])
	var kd := float(params["kd"])
	var bias := float(params["bias"])
	var push := float(spec["push"])
	var fall_angle := float(spec["fall_angle"])
	var theta := 0.0
	var omega := 0.0
	var past_theta := PackedFloat64Array()
	var past_omega := PackedFloat64Array()
	past_theta.resize(delay)
	past_omega.resize(delay)
	var edge := 0
	var effort := 0.0
	var fell := false
	var ticks := 0
	for i in total:
		if i % 100 == 0:
			@warning_ignore("integer_division")
			omega += push * (1.0 + wind) * mix(world_seed, trial, i / 100, 5)
		var slot := i % delay
		var sensed_theta := past_theta[slot]
		var sensed_omega := past_omega[slot]
		past_theta[slot] = theta
		past_omega[slot] = omega
		var torque := -(kp * (sensed_theta - bias) + kd * sensed_omega)
		if torque > limit:
			torque = limit
			edge += 1
		elif torque < -limit:
			torque = -limit
			edge += 1
		effort += absf(torque) * DT
		omega += (G / h * (theta - theta * theta * theta / 6.0) + torque / (m * h * h)) * DT
		theta += omega * DT
		ticks = i + 1
		if absf(theta) > fall_angle:
			fell = true
			break
	var seconds := ticks * DT
	var impulse := m * h * absf(omega) if fell else 0.0
	return {"seconds": seconds, "fell": fell, "edge_ticks": edge, "effort": effort, "lean": theta,
		"step_impulse": impulse, "over_limit": impulse > float(body["impulse_limit"]), "score": seconds}


static func _mean(params: Dictionary, one: Callable, flags: Dictionary) -> float:
	var total := 0.0
	for k in EVALS:
		var result: Dictionary = one.call(params, k)
		total += float(result["score"])
		for flag in flags:
			if result.get(flag, false):
				flags[flag] += 1
	return r4(total / EVALS)


static func practise(spec: Dictionary, params: Dictionary, tries: int, world_seed: int, done: int,
		one: Callable) -> Dictionary:
	var names: Array = spec["params"].keys()
	names.sort()
	var flags := {"slipped": 0, "fell": 0, "over_limit": 0}
	var best := _mean(params, one, flags)
	var first := best
	var kept := 0
	for i in tries:
		var candidate := {}
		for j in names.size():
			var name: String = names[j]
			var lo := float(spec["params"][name][0])
			var hi := float(spec["params"][name][1])
			candidate[name] = r4(clip(float(params[name]) + STEP * (hi - lo) * mix(world_seed, done + i, j, 7), lo, hi))
		var score := _mean(candidate, one, flags)
		if score > best:
			params = candidate
			best = score
			kept += 1
	return {"params": params, "first": first, "best": best, "kept": kept, "flags": flags}
