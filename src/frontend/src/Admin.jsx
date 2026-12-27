import React from 'react';
import { request } from './api.js';
import { Brand } from './AccountViews.jsx';

const STATUSES = {
  queued: 'В очереди',
  running: 'В работе',
  completed: 'Завершён',
  failed: 'Ошибка',
  cancelled: 'Отменён',
  interrupted: 'Прерван',
};
const OUTCOMES = {
  recommendation: 'Рекомендация',
  clarification: 'Уточнение',
  rejection: 'Отказ',
  escalation: 'Ручная проверка',
  info: 'Справка',
};

const rubles = new Intl.NumberFormat('ru-RU', {
  style: 'currency',
  currency: 'RUB',
  maximumFractionDigits: 5,
});

function price(value) {
  return value == null ? 'Ставка не задана' : rubles.format(value);
}

function finalCost(row) {
  if (row.pending) return 'В обработке';
  if (row.calls === row.reported_calls) return price(row.final_rub);
  if (!row.reported_calls) return 'Расход неизвестен';
  return row.known_rub == null ? 'Неполные данные' : `От ${price(row.known_rub)}`;
}

export function RunCosts({ rows }) {
  return (
    <section className="admin-runs">
      <h2>Стоимость запросов</h2>
      <p>
        Для Max указан эквивалент по справочной ставке 0,65 ₽ за 1 000 токенов. В пределах
        бесплатной квоты оплата составляет 0 ₽.
      </p>
      {rows.length === 0 ? (
        <p>Новые запросы появятся здесь после отправки сообщения.</p>
      ) : (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Время приёма</th>
                <th>Запуск</th>
                <th>Модель</th>
                <th>Прогноз на один вызов</th>
                <th>Вызовы</th>
                <th>Токены по ответам</th>
                <th>Уточнённая сумма</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.run_id}>
                  <td>{new Date(row.accepted_at).toLocaleString('ru-RU')}</td>
                  <td>
                    <code>{row.run_id}</code>
                  </td>
                  <td>{row.model || 'Локальный разбор'}</td>
                  <td>
                    {price(row.estimated_rub)}
                    <br />
                    {row.estimated_tokens} ток.
                  </td>
                  <td>{row.calls}</td>
                  <td>
                    {row.reported_calls || (!row.pending && !row.calls) ? row.known_tokens : '—'}
                    {row.calls > row.reported_calls && (
                      <small>
                        {' '}
                        С данными: {row.reported_calls} из {row.calls}
                      </small>
                    )}
                  </td>
                  <td>{finalCost(row)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export default function Admin({ user, onLogout }) {
  const [report, setReport] = React.useState(null);
  const [filter, setFilter] = React.useState('');
  const [pending, setPending] = React.useState(false);
  const [error, setError] = React.useState('');

  const [revision, setRevision] = React.useState(0);

  React.useEffect(() => {
    if (user.role !== 'admin') return;
    const controller = new AbortController();
    let timer;
    async function refresh() {
      try {
        const data = await request('/api/v1/admin/diagnostics', { signal: controller.signal });
        if (controller.signal.aborted) return;
        setReport(data);
        setError('');
      } catch (error) {
        if (controller.signal.aborted) return;
        setError(error.message);
        if (error.status === 401 || error.status === 403) {
          setReport(null);
          setPending(false);
          return;
        }
      }
      setPending(false);
      timer = setTimeout(refresh, 3000);
    }
    setPending(true);
    refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [user.role, revision]);

  return (
    <div className="admin-layout">
      <header className="admin-nav">
        <Brand />
        <nav>
          <a href="/">К поездкам</a>
          <button className="text-button" onClick={onLogout}>
            Выйти
          </button>
        </nav>
      </header>
      <main className="standalone-panel admin-panel">
        <div className="admin-heading">
          <h1>Диагностика</h1>
          {user.role === 'admin' && (
            <button
              className="secondary"
              onClick={() => setRevision((value) => value + 1)}
              disabled={pending}
            >
              {pending ? 'Обновляем…' : 'Обновить данные'}
            </button>
          )}
        </div>
        {user.role !== 'admin' && <p role="alert">Доступ только для администраторов.</p>}
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        {report && (
          <>
            <dl className="admin-metrics">
              <div>
                <dt>Аккаунты</dt>
                <dd>{report.accounts}</dd>
              </div>
              <div>
                <dt>Поездки</dt>
                <dd>{report.sessions}</dd>
              </div>
              <div>
                <dt>Планировщик</dt>
                <dd>Детерминированный</dd>
              </div>
              <div>
                <dt>Разбор запросов</dt>
                <dd>{report.llm_configured ? 'GigaChat настроен' : 'Локальный'}</dd>
              </div>
            </dl>
            <RunCosts rows={report.run_costs ?? []} />
            <section className="admin-runs">
              <div className="admin-heading">
                <h2>Последние поездки</h2>
                <label className="group-picker">
                  Статус запуска
                  <select value={filter} onChange={(event) => setFilter(event.target.value)}>
                    <option value="">Все статусы</option>
                    {Object.entries(STATUSES).map(([key, label]) => (
                      <option key={key} value={key}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Обновлено</th>
                      <th>Поездка / запуск</th>
                      <th>Группа</th>
                      <th>Статус</th>
                      <th>Последний результат</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.recent_sessions
                      .filter((row) => !filter || row.status === filter)
                      .map((row) => (
                        <tr key={row.session_id}>
                          <td>{new Date(row.updated_at).toLocaleString('ru-RU')}</td>
                          <td>
                            <code>{row.session_id}</code>
                            {row.run_id && <code>{row.run_id}</code>}
                          </td>
                          <td>{row.group_id || '—'}</td>
                          <td>{STATUSES[row.status] || row.status || 'Без запуска'}</td>
                          <td>{OUTCOMES[row.outcome] || row.outcome || '—'}</td>
                        </tr>
                      ))}
                    {!report.recent_sessions.some((row) => !filter || row.status === filter) && (
                      <tr>
                        <td colSpan={5}>Поездок с таким статусом пока нет</td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}
      </main>
    </div>
  );
}
