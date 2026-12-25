import { useEffect, useRef } from 'react';

const COLORS = ['#efd16f', '#d95b4f', '#8fd8ff', '#f3efe4', '#9fe3a8', '#c3afff'];
const SPEED_SCALE = 1.5;
const SPRITE_COLUMNS = 5;
const SPRITE_ROWS = 1;
const SPRITE_SCALE = 2;
const GROW_PORTION = .18;

type Spark = {
  x: number;
  y: number;
  vx: number;
  vy: number;
  age: number;
  life: number;
  peak: number;
  color: string;
};

type PendingBurst = {
  x: number;
  y: number;
  delay: number;
  color: string;
  count: number;
};

function mixColor(color: string, target: string, amount: number) {
  const from = parseInt(color.slice(1), 16);
  const to = parseInt(target.slice(1), 16);
  const channels = [16, 8, 0].map(shift => {
    const a = (from >> shift) & 255;
    const b = (to >> shift) & 255;
    return Math.round(a + (b - a) * amount);
  });
  return '#' + channels.map(value => value.toString(16).padStart(2, '0')).join('');
}

function colorVariants(color: string) {
  return [
    mixColor(color, '#000000', .22),
    mixColor(color, '#000000', .1),
    color,
    mixColor(color, '#ffffff', .12),
    mixColor(color, '#ffffff', .26),
  ];
}

const COLOR_VARIANTS = new Map(COLORS.map(color => [color, colorVariants(color)]));
const TINT_COLORS = [...new Set(COLORS.flatMap(color => COLOR_VARIANTS.get(color)!))];

function tintedSheet(image: HTMLImageElement, color: string) {
  const canvas = document.createElement('canvas');
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  ctx.imageSmoothingEnabled = false;
  ctx.drawImage(image, 0, 0);
  ctx.globalCompositeOperation = 'source-in';
  ctx.fillStyle = color;
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  return canvas;
}

function eatsKey(target: EventTarget | null) {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  return !!target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])');
}

function playSound(base: HTMLAudioElement | null, volume: number, rate = 1) {
  if (!base || base.error || base.readyState < 2) return;
  const node = new Audio(base.src);
  node.volume = volume;
  node.playbackRate = rate;
  void node.play().catch(() => {});
}

export default function Fireworks({ burst = 0, sound = false }: { burst?: number; sound?: boolean }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const burstRef = useRef(burst);
  const soundRef = useRef(sound);
  const keyRef = useRef(0);

  useEffect(() => {
    burstRef.current = burst;
  }, [burst]);

  useEffect(() => {
    soundRef.current = sound;
  }, [sound]);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || event.repeat || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.code !== 'KeyF' && event.key.toLowerCase() !== 'f') return;
      if (eatsKey(event.target)) return;
      keyRef.current += 1;
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext('2d');
    if (!canvas || !ctx) return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

    const burstSound = new Audio('/crackle01.wav');
    burstSound.preload = 'auto';

    const image = new Image();
    image.decoding = 'async';
    let cellWidth = 0;
    let cellHeight = 0;
    let sheets = new Map<string, HTMLCanvasElement>();
    image.onload = () => {
      cellWidth = image.naturalWidth / SPRITE_COLUMNS;
      cellHeight = image.naturalHeight / SPRITE_ROWS;
      sheets = new Map();
      for (const color of TINT_COLORS) {
        const sheet = tintedSheet(image, color);
        if (sheet) sheets.set(color, sheet);
      }
    };
    image.src = '/fireworks.png';

    let width = 0;
    let height = 0;
    let sparks: Spark[] = [];
    let pending: PendingBurst[] = [];
    let seenBurst = burstRef.current;
    let seenKey = keyRef.current;
    let frame = 0;
    let last = 0;

    function spawnBurst(burst: PendingBurst) {
      if (sparks.length > 520) return false;
      const baseAngle = Math.random() * Math.PI * 2;
      const variants = COLOR_VARIANTS.get(burst.color) ?? [burst.color];
      for (let i = 0; i < burst.count; i++) {
        const angle = baseAngle + (i / burst.count) * Math.PI * 2 + (Math.random() - .5) * .25;
        const speed = (80 + Math.random() * 150) * SPEED_SCALE;
        sparks.push({
          x: burst.x,
          y: burst.y,
          vx: Math.cos(angle) * speed,
          vy: Math.sin(angle) * speed * .9,
          age: 0,
          life: 1.05 + Math.random() * .95,
          peak: 1 + Math.floor(Math.random() * SPRITE_COLUMNS * SPRITE_ROWS),
          color: variants[Math.floor(Math.random() * variants.length)],
        });
      }
      return true;
    }

    function enqueueTradeFireworks() {
      const positions = [.18, .5, .82];
      for (let i = 0; i < positions.length; i++) {
        pending.push({
          x: width * (positions[i] + (Math.random() - .5) * .12),
          y: height * (.14 + Math.random() * .3),
          delay: i * .18 + Math.random() * .04,
          color: COLORS[Math.floor(Math.random() * COLORS.length)],
          count: 34 + Math.floor(Math.random() * 22),
        });
      }
    }

    function resize() {
      width = window.innerWidth;
      height = window.innerHeight;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas!.width = Math.round(width * dpr);
      canvas!.height = Math.round(height * dpr);
      canvas!.style.width = width + 'px';
      canvas!.style.height = height + 'px';
      ctx!.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx!.imageSmoothingEnabled = false;
    }

    function tick(time: number) {
      const dt = last ? Math.min(.05, (time - last) / 1000) : 0;
      last = time;
      if (burstRef.current > seenBurst) {
        const count = Math.min(3, burstRef.current - seenBurst);
        seenBurst = burstRef.current;
        for (let i = 0; i < count; i++) enqueueTradeFireworks();
      }
      if (keyRef.current > seenKey) {
        const count = Math.min(3, keyRef.current - seenKey);
        seenKey = keyRef.current;
        for (let i = 0; i < count; i++) enqueueTradeFireworks();
      }
      for (let i = pending.length - 1; i >= 0; i--) {
        const burst = pending[i];
        burst.delay -= dt;
        if (burst.delay > 0) continue;
        pending.splice(i, 1);
        if (spawnBurst(burst) && soundRef.current) playSound(burstSound, .55, .9 + Math.random() * .2);
      }
      ctx!.clearRect(0, 0, width, height);
      const drag = Math.exp(-1.25 * dt);
      for (let i = sparks.length - 1; i >= 0; i--) {
        const spark = sparks[i];
        spark.age += dt;
        if (spark.age >= spark.life || spark.y > height + 40 || spark.x < -60 || spark.x > width + 60) {
          sparks.splice(i, 1);
          continue;
        }
        spark.vx *= drag;
        spark.vy = spark.vy * drag + 45 * dt;
        spark.x += spark.vx * dt;
        spark.y += spark.vy * dt;
        const progress = spark.age / spark.life;
        const level = progress < GROW_PORTION
          ? spark.peak * (progress / GROW_PORTION)
          : spark.peak * Math.max(0, (1 - progress) / (1 - GROW_PORTION));
        if (level < .5) continue;
        const frame = Math.min(SPRITE_COLUMNS * SPRITE_ROWS - 1, Math.round(level) - 1);
        const fade = progress < GROW_PORTION
          ? 1
          : Math.min(1, ((1 - progress) / (1 - GROW_PORTION)) * 2.2);
        ctx!.globalAlpha = fade;
        const sheet = sheets.get(spark.color);
        if (sheet && cellWidth && cellHeight) {
          const sx = (frame % SPRITE_COLUMNS) * cellWidth;
          const sy = Math.floor(frame / SPRITE_COLUMNS) * cellHeight;
          const w = cellWidth * SPRITE_SCALE;
          const h = cellHeight * SPRITE_SCALE;
          ctx!.drawImage(
            sheet,
            sx, sy, cellWidth, cellHeight,
            Math.round(spark.x - w / 2), Math.round(spark.y - h / 2), w, h,
          );
        } else {
          ctx!.fillStyle = spark.color;
          ctx!.beginPath();
          ctx!.arc(spark.x, spark.y, Math.max(.5, (frame + 1) * SPRITE_SCALE * .5), 0, Math.PI * 2);
          ctx!.fill();
        }
      }
      ctx!.globalAlpha = 1;
      frame = requestAnimationFrame(tick);
    }

    resize();
    window.addEventListener('resize', resize, { passive: true });
    frame = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener('resize', resize);
      image.onload = null;
    };
  }, []);

  return <canvas ref={ref} className="fireworks" aria-hidden="true" />;
}
