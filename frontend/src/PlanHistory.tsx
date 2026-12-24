import type { Planner } from './types';

export default function PlanHistory({ plan, seat }: { plan: Planner; seat: number }) {
  const count = plan.history.length;
  return <section className="panel plan-history" aria-label="Решения Стратега">
    <div className="row">
      <h3>План соперника P{seat}</h3>
      <small>{plan.paused ? 'Локально' : `${plan.model} · решений ${count} / ${plan.max_reviews}`}</small>
    </div>
    {plan.instruction && <details><summary>Инструкция для агента</summary><p>{plan.instruction}</p></details>}
    {!count && !plan.paused && <p>Переговоры начнутся при входящем предложении, появлении станции у соперника или в третьем раунде.</p>}
    {plan.paused && <p role="status">{plan.paused}</p>}
    {[...plan.history].reverse().map((entry, i) => {
      return <details key={count - i} open={i === 0}>
        <summary>Раунд {entry.round} · {entry.adopted ? 'План изменён' : 'План сохранён'}</summary>
        <small>{entry.trigger}</small>
        {entry.skipped && <p>Пропущено из-за лимита — {entry.skipped.excess}. Ошибок в условиях — {entry.skipped.invalid}.</p>}
        {entry.changes.length>0 && <>
          <small>Новые условия</small>
          <ul>{entry.changes.map(change=><li key={change}>{change}</li>)}</ul>
        </>}
        {entry.reason!==plan.paused && <p>{entry.reason}</p>}
      </details>;
    })}
    <small>Запросов {plan.calls} · учтено ${plan.spent.toFixed(4)} · P1 — вы</small>
  </section>;
}
