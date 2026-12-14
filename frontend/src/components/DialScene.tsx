"use client";

// The 3D picture beside the sign-in form, drawn with three.js through React Three Fiber.
// Five thin rings around a small sphere, like the dial of a combination lock. Each ring has a bead.
//   locked     – the password step: the rings drift and tumble, each on its own axis
//   unlocking  – the code step: they slow down and lean towards one another
//   open       – signed in: they settle into flat circles, the beads line up at the top, a ripple goes out
// A wrong password or code makes the dial tremble. The whole dial leans a little towards the mouse.
//
// three.js only runs in the browser, so LoginFlow loads this file with next/dynamic and { ssr: false }.
// Every shape is made in code: there are no model files or images to download.

import { Component, useEffect, useRef, type ReactNode, type RefObject } from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { Environment, Lightformer } from "@react-three/drei";
import { Euler, MathUtils, Quaternion, Vector3, type Group, type Mesh, type MeshBasicMaterial } from "three";
import { useReducedMotion } from "@/lib/useReducedMotion";
import type { Theme } from "@/lib/theme";

export type DialStage = "locked" | "unlocking" | "open";

type Pointer = RefObject<{ x: number; y: number }>;

// Colours for day and night. One ring and the core carry the brand indigo.
const PALETTE = {
  light: { line: "#27272a", accent: "#4338ca", core: "#4338ca", glow: 0.15 },
  dark: { line: "#e4e4e7", accent: "#818cf8", core: "#6366f1", glow: 0.9 },
};

// radius, how fast it tumbles around x and y, how fast it spins, where it starts
const RINGS = [
  { radius: 0.62, tx: 0.42, ty: 0.31, spin: 0.9, start: [0.4, 1.1, 0.3] },
  { radius: 0.92, tx: -0.28, ty: 0.37, spin: -0.7, start: [1.3, 0.2, 2.1] },
  { radius: 1.22, tx: 0.21, ty: -0.24, spin: 0.55, start: [2.2, 1.7, 4.0] },
  { radius: 1.52, tx: -0.17, ty: 0.19, spin: -0.45, start: [0.9, 2.6, 1.2], accent: true },
  { radius: 1.82, tx: 0.13, ty: -0.15, spin: 0.35, start: [2.8, 0.6, 5.2] },
] as const;

const ALIGN = { locked: 0, unlocking: 0.45, open: 1 }; // how flat the rings lie at each stage
const TOP = Math.PI / 2; // where the beads line up when the dial is open
const FLAT = new Quaternion(); // facing the camera
const Z = new Vector3(0, 0, 1);

/** Move a value part of the way to its target each frame (straight there when motion is reduced). */
function towards(current: number, target: number, speed: number, dt: number, instant: boolean) {
  return instant ? target : MathUtils.damp(current, target, speed, dt);
}

/** The mouse position over the whole window, from -1 to 1 on each axis. */
function useWindowPointer(): Pointer {
  const pointer = useRef({ x: 0, y: 0 });
  useEffect(() => {
    const move = (e: PointerEvent) => {
      pointer.current.x = (e.clientX / window.innerWidth) * 2 - 1;
      pointer.current.y = -((e.clientY / window.innerHeight) * 2 - 1);
    };
    window.addEventListener("pointermove", move);
    return () => window.removeEventListener("pointermove", move);
  }, []);
  return pointer;
}

type Props = { stage: DialStage; shake: number; theme: Theme; reduced: boolean };

// ---------- One ring with its bead ----------

function Ring({ index, align, reduced, color }: { index: number; align: RefObject<number>; reduced: boolean; color: string }) {
  const ring = RINGS[index];
  const group = useRef<Group>(null!);
  // Each ring's own motion, kept between frames.
  const state = useRef<{ x: number; y: number; spin: number }>({ x: ring.start[0], y: ring.start[1], spin: ring.start[2] });
  const scratch = useRef({ euler: new Euler(), free: new Quaternion(), spin: new Quaternion() });

  useFrame((_, dt) => {
    const a = align.current;
    const s = state.current;
    const { euler, free, spin } = scratch.current;
    if (!reduced) {
      // Tumble and spin freely, slowing down as the dial settles.
      s.x += ring.tx * dt * (1 - a);
      s.y += ring.ty * dt * (1 - a);
      s.spin += ring.spin * dt * (1 - a);
    }
    // Pull the bead towards the top: the nearest "top" so it never spins the long way round.
    const top = TOP + Math.round((s.spin - TOP) / (Math.PI * 2)) * Math.PI * 2;
    s.spin = reduced ? (a === 1 ? top : s.spin) : MathUtils.damp(s.spin, top, 7 * a * a, dt);

    free.setFromEuler(euler.set(s.x, s.y, 0));
    group.current.quaternion.slerpQuaternions(free, FLAT, a).multiply(spin.setFromAxisAngle(Z, s.spin));
  });

  return (
    <group ref={group}>
      <mesh>
        <torusGeometry args={[ring.radius, 0.008, 16, 240]} />
        <meshStandardMaterial color={color} roughness={0.35} metalness={0.2} />
      </mesh>
      <mesh position={[ring.radius, 0, 0]}>
        <sphereGeometry args={[0.042, 24, 24]} />
        <meshStandardMaterial color={color} roughness={0.3} metalness={0.2} />
      </mesh>
    </group>
  );
}

// ---------- The dial ----------

function Dial({ stage, shake, theme, reduced, pointer }: Props & { pointer: Pointer }) {
  const colors = PALETTE[theme];
  const root = useRef<Group>(null!); // leans towards the mouse, trembles on errors
  const core = useRef<Mesh>(null!);
  const ripple = useRef<Mesh>(null!);
  const rippleMaterial = useRef<MeshBasicMaterial>(null!);
  const align = useRef<number>(ALIGN[stage]);
  const shakeLeft = useRef(0);
  const seenShake = useRef(shake);
  const rippleAt = useRef(-10); // clock time of the last ripple
  const seenStage = useRef(stage);

  useEffect(() => {
    if (shake === seenShake.current) return;
    seenShake.current = shake;
    if (!reduced) shakeLeft.current = 1;
  }, [shake, reduced]);

  useFrame((state, dt) => {
    const t = state.clock.elapsedTime;

    // A ripple each time the dial moves on (code step, signed in).
    if (stage !== seenStage.current) {
      if (stage !== "locked" && !reduced) rippleAt.current = t;
      seenStage.current = stage;
    }

    align.current = towards(align.current, ALIGN[stage], stage === "open" ? 2.6 : 1.6, dt, reduced);

    // Lean towards the mouse.
    root.current.rotation.y = towards(root.current.rotation.y, pointer.current.x * 0.28, 2.5, dt, reduced);
    root.current.rotation.x = towards(root.current.rotation.x, -pointer.current.y * 0.18, 2.5, dt, reduced);

    // Tremble after a wrong password or code.
    if (shakeLeft.current > 0) {
      shakeLeft.current = Math.max(0, shakeLeft.current - dt * 2.2);
      root.current.position.x = Math.sin(t * 46) * 0.07 * shakeLeft.current;
    } else {
      root.current.position.x = 0;
    }

    // The core breathes; it grows a little once open.
    const breathe = reduced ? 0 : Math.sin(t * (stage === "unlocking" ? 3 : 1.4)) * 0.05;
    const size = towards(core.current.scale.x, (stage === "open" ? 1.35 : 1) + breathe, 4, dt, reduced);
    core.current.scale.setScalar(size);

    // The ripple grows and fades over 1.6 seconds.
    const p = (t - rippleAt.current) / 1.6;
    ripple.current.visible = p >= 0 && p < 1;
    if (ripple.current.visible) {
      ripple.current.scale.setScalar(0.3 + p * 2.6);
      rippleMaterial.current.opacity = (1 - p) * (1 - p) * 0.5;
    }
  });

  return (
    <group ref={root}>
      {RINGS.map((ring, i) => (
        <Ring key={i} index={i} align={align} reduced={reduced} color={"accent" in ring ? colors.accent : colors.line} />
      ))}
      <mesh ref={core}>
        <sphereGeometry args={[0.2, 48, 48]} />
        <meshPhysicalMaterial
          color={colors.core}
          emissive={colors.core}
          emissiveIntensity={colors.glow}
          roughness={0.2}
          clearcoat={1}
          clearcoatRoughness={0.1}
        />
      </mesh>
      <mesh ref={ripple} visible={false}>
        <ringGeometry args={[0.98, 1, 128]} />
        <meshBasicMaterial ref={rippleMaterial} color={colors.accent} transparent opacity={0} depthWrite={false} />
      </mesh>
    </group>
  );
}

function Scene({ stage, shake, theme, reduced }: Props) {
  const pointer = useWindowPointer();
  const width = useThree((s) => s.viewport.width);
  const invalidate = useThree((s) => s.invalidate);
  const scale = Math.min(1, width / 4.4); // shrink a little when the panel is narrow

  // With reduced motion the scene only redraws when asked: redraw when something changes.
  useEffect(() => {
    invalidate();
  }, [stage, theme, invalidate]);

  return (
    <>
      <ambientLight intensity={theme === "dark" ? 0.5 : 0.9} />
      <directionalLight position={[2, 4, 5]} intensity={1.6} />
      <group scale={scale} position={[0, 0.35, 0]}>
        <Dial stage={stage} shake={shake} theme={theme} reduced={reduced} pointer={pointer} />
      </group>
      {/* Soft studio lights for the shine on the rings and the core, made in code. */}
      <Environment resolution={128} frames={1}>
        <Lightformer form="rect" intensity={2} position={[0, 4, 2]} scale={[8, 2, 1]} />
        <Lightformer form="ring" intensity={2} color="#a5b4fc" position={[-4, 0, 3]} scale={2} />
      </Environment>
    </>
  );
}

/** If WebGL isn't available, show nothing rather than an error (the panel is decoration). */
class SceneBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? null : this.props.children;
  }
}

export default function DialScene({ stage, shake, theme }: { stage: DialStage; shake: number; theme: Theme }) {
  const reduced = useReducedMotion();
  return (
    <SceneBoundary>
      <div className="h-full w-full animate-in fade-in duration-1000">
        <Canvas
          dpr={[1, 2]}
          camera={{ position: [0, 0, 8], fov: 35 }}
          gl={{ antialias: true, alpha: true }}
          frameloop={reduced ? "demand" : "always"}
        >
          <Scene stage={stage} shake={shake} theme={theme} reduced={reduced} />
        </Canvas>
      </div>
    </SceneBoundary>
  );
}
