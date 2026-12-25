// Короткая волна снега при покупке. После анимации браузер не рисует новые кадры.
export default function PurchaseSnow() {
  return <div className="snow" aria-hidden="true">
    {Array.from({length: 48}, (_, i) => <span key={i} style={{
      left: (i * 43 % 100) + '%',
      animationDelay: (i * 137 % 830) + 'ms',
      animationDuration: (1500 + i * 57 % 900) + 'ms',
      backgroundPosition: -(i % 6) * 18 + 'px ' + -(i % 3) * 18 + 'px',
    }}/>)}
  </div>;
}
