import { useEffect, useRef } from 'react';

const COLUMNS = 6;
const ROWS = 3;
const FRAMES = COLUMNS * ROWS;
const SNOW_SCALE = 2;

type Flake = {
  x: number;
  y: number;
  frame: number;
  speed: number;
  drift: number;
  phase: number;
  alpha: number;
};

export default function Snow() {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext('2d');
    if (!canvas || !ctx) return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

    let width = 0;
    let height = 0;
    let flakes: Flake[] = [];
    let frame = 0;
    let last = 0;
    let scroll = 0;
    let cleanup = () => {};
    let spriteWidth = 0;
    let spriteHeight = 0;

    function spawn(anywhere: boolean): Flake {
      return {
        x: Math.random() * width,
        y: anywhere ? Math.random() * height : -spriteHeight,
        frame: Math.floor(Math.random() * FRAMES),
        speed: 22 + Math.random() * 38 + SNOW_SCALE * 7,
        drift: 9 + Math.random() * 16,
        phase: Math.random() * Math.PI * 2,
        alpha: .22 + Math.random() * .4,
      };
    }

    const image = new Image();
    image.decoding = 'async';
    image.onload = () => {
      const cellWidth = image.naturalWidth / COLUMNS;
      const cellHeight = image.naturalHeight / ROWS;
      spriteWidth = cellWidth * SNOW_SCALE;
      spriteHeight = cellHeight * SNOW_SCALE;

      function resize() {
        width = window.innerWidth;
        height = window.innerHeight;
        scroll = window.scrollY;
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        canvas!.width = Math.round(width * dpr);
        canvas!.height = Math.round(height * dpr);
        canvas!.style.width = width + 'px';
        canvas!.style.height = height + 'px';
        ctx!.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx!.imageSmoothingEnabled = false;
        const count = Math.min(160, Math.max(50, Math.round(width * height / 18000)));
        flakes = Array.from({ length: count }, () => spawn(true));
      }

      function tick(time: number) {
        // Фоновому снегу достаточно 30 кадров в секунду.
        if (time - last < 32) {
          frame = requestAnimationFrame(tick);
          return;
        }
        const dt = last ? Math.min(.05, (time - last) / 1000) : 0;
        last = time;
        const scrollDelta = window.scrollY - scroll;
        scroll += scrollDelta;
        ctx!.clearRect(0, 0, width, height);
        for (let i = 0; i < flakes.length; i++) {
          const flake = flakes[i];
          flake.y += flake.speed * dt - scrollDelta;
          flake.phase += dt * .9;
          flake.x += Math.sin(flake.phase) * flake.drift * dt;
          if (flake.y - spriteHeight > height) {
            flakes[i] = spawn(false);
            continue;
          }
          if (flake.y + spriteHeight < 0) {
            flake.y = height + spriteHeight;
          }
          if (flake.x < -spriteWidth) flake.x = width + spriteWidth;
          else if (flake.x > width + spriteWidth) flake.x = -spriteWidth;
          const sx = (flake.frame % COLUMNS) * cellWidth;
          const sy = Math.floor(flake.frame / COLUMNS) * cellHeight;
          ctx!.globalAlpha = flake.alpha;
          ctx!.drawImage(
            image,
            sx, sy, cellWidth, cellHeight,
            Math.round(flake.x - spriteWidth / 2), Math.round(flake.y - spriteHeight / 2),
            spriteWidth, spriteHeight,
          );
        }
        ctx!.globalAlpha = 1;
        frame = requestAnimationFrame(tick);
      }

      resize();
      window.addEventListener('resize', resize, { passive: true });
      frame = requestAnimationFrame(tick);
      cleanup = () => {
        cancelAnimationFrame(frame);
        window.removeEventListener('resize', resize);
      };
    };
    image.src = '/snowflakes.png';

    return () => {
      image.onload = null;
      cleanup();
    };
  }, []);

  return <canvas ref={ref} className="snow" aria-hidden="true" />;
}

// Короткая волна снега при покупке. После анимации браузер не рисует новые кадры.
export function PurchaseSnow() {
  return <div className="snow" aria-hidden="true">
    {Array.from({length: 48}, (_, i) => <span key={i} style={{
      left: (i * 43 % 100) + '%',
      animationDelay: (i * 137 % 830) + 'ms',
      animationDuration: (1500 + i * 57 % 900) + 'ms',
      backgroundPosition: -(i % 6) * 18 + 'px ' + -(i % 3) * 18 + 'px',
    }}/>)}
  </div>;
}
