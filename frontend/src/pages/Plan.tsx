import { useEffect, useState } from 'react'
import { api, type Plan as P, type PlanDay, type PlanTask } from '../api'
import { ErrorBox, Loading, Panel, Tag } from '../ui'

// Study plan (ADR-035): a day-by-day checklist stored in the user's DB; ticks are saved immediately.
const today = () => new Date().toLocaleDateString('sv-SE')   // local YYYY-MM-DD
const fmtDay = (d: string) => new Date(`${d}T00:00:00`).toLocaleDateString('vi-VN', { weekday: 'long', day: '2-digit', month: '2-digit' })
const mins = (ts: PlanTask[]) => ts.reduce((a, t) => a + (t.minutes ?? 0), 0)
const fmtMin = (m: number) => m >= 60 ? `${Math.floor(m / 60)} giờ${m % 60 ? ` ${m % 60} phút` : ''}` : `${m} phút`

function usePlan() {
  const [plan, setPlan] = useState<P | null | undefined>(undefined)
  const [err, setErr] = useState<unknown>(null)
  useEffect(() => { api.plan().then(setPlan).catch(setErr) }, [])
  const tick = (id: string, done: boolean) => api.tickPlanTask(id, done).then(setPlan).catch(setErr)
  return { plan, err, tick }
}

function TaskList({ tasks, tick }: { tasks: PlanTask[]; tick: (id: string, done: boolean) => void }) {
  return (
    <ul className="divide-y divide-slate-100 dark:divide-slate-800">
      {tasks.map(t => (
        <li key={t.id} className="flex items-start gap-3 py-2">
          <input type="checkbox" className="mt-1 h-4 w-4 shrink-0 accent-indigo-600" checked={t.done}
            aria-label={`Đã làm: ${t.text}`} onChange={e => tick(t.id, e.target.checked)} />
          <div className={`min-w-0 flex-1 text-sm ${t.done ? 'text-slate-400 line-through' : ''}`}>{t.text}</div>
          {t.minutes ? <span className="shrink-0 text-xs text-slate-500">{fmtMin(t.minutes)}</span> : null}
          {t.link ? <a href={t.link} className="shrink-0 text-sm text-indigo-600 hover:underline dark:text-indigo-300">Mở →</a> : null}
        </li>
      ))}
    </ul>
  )
}

function DayPanel({ day, tick }: { day: PlanDay; tick: (id: string, done: boolean) => void }) {
  const t = today(), done = day.tasks.filter(x => x.done).length
  const state = day.date === t ? 'today' : day.date < t ? 'past' : 'future'
  return (
    <div className={state === 'today' ? 'rounded-xl ring-2 ring-indigo-500' : state === 'past' ? 'opacity-70' : ''}>
      <Panel title={<span className="flex flex-wrap items-center gap-2">
        <span className="capitalize">{fmtDay(day.date)}</span><span>· {day.title}</span>
        {state === 'today' && <Tag tone="indigo">Hôm nay</Tag>}
        {day.tasks.length > 0 && <Tag tone={done === day.tasks.length ? 'emerald' : 'slate'}>{done}/{day.tasks.length} việc</Tag>}
        {mins(day.tasks) > 0 && <Tag>~{fmtMin(mins(day.tasks))}</Tag>}
      </span>}>
        {day.note && <p className="mb-2 text-sm text-slate-500">{day.note}</p>}
        <TaskList tasks={day.tasks} tick={tick} />
      </Panel>
    </div>
  )
}

export default function Plan() {
  const { plan, err, tick } = usePlan()
  if (err) return <ErrorBox error={err} />
  if (plan === undefined) return <Loading />
  if (!plan) return <Panel><p className="text-sm text-slate-500">Chưa có kế hoạch học. Nhờ Claude lập kế hoạch rồi đưa lên đây.</p></Panel>
  const all = plan.days.flatMap(d => d.tasks), done = all.filter(t => t.done).length
  const pct = all.length ? Math.round(done / all.length * 100) : 0
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">{plan.title}</h1>
        {plan.note && <p className="text-sm text-slate-500">{plan.note}</p>}
        <div className="mt-3 flex items-center gap-3 text-sm">
          <div className="h-2 flex-1 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800" role="progressbar"
            aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label="Tiến độ kế hoạch">
            <div className="h-full bg-indigo-600" style={{ width: `${pct}%` }} />
          </div>
          <span className="shrink-0 text-slate-500">{done}/{all.length} việc · {pct}%</span>
        </div>
      </div>
      {plan.days.map(d => <DayPanel key={d.date} day={d} tick={tick} />)}
      {plan.tips.length > 0 && (
        <Panel title="Ghi nhớ khi luyện">
          <div className="space-y-2">
            {plan.tips.map(tp => (
              <details key={tp.title} className="rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
                <summary className="cursor-pointer text-sm font-medium">{tp.title}</summary>
                <ul className="jp mt-2 list-disc space-y-1 pl-5 text-sm">{tp.items.map((x, i) => <li key={i}>{x}</li>)}</ul>
              </details>
            ))}
          </div>
        </Panel>
      )}
    </div>
  )
}

/** Dashboard card: today's tasks of the plan (hidden when there is no plan or nothing planned today). */
export function TodayPlan() {
  const { plan, tick } = usePlan()
  const day = plan?.days.find(d => d.date === today())
  if (!day) return null
  const done = day.tasks.filter(t => t.done).length
  return (
    <Panel title={`Kế hoạch hôm nay · ${day.title} (${done}/${day.tasks.length})`}
      action={<a href="#/plan" className="text-sm text-indigo-600 hover:underline dark:text-indigo-300">Xem cả kế hoạch →</a>}>
      <TaskList tasks={day.tasks} tick={tick} />
    </Panel>
  )
}
