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

export default function Admin({ user, onLogout }) {
  const [report, setReport] = React.useState(null);
  const [filter, setFilter] = React.useState('');
  const [pending, setPending] = React.useState(false);
  const [error, setError] = React.useState('');

  async function refresh() {
    setPending(true);
    setError('');
    try {
      setReport(await request('/api/v1/admin/diagnostics'));
    } catch (error) {
      setReport(null);
      setError(error.message);
    } finally {
      setPending(false);
    }
  }

  React.useEffect(() => {
    if (user.role === 'admin') refresh();
  }, [user.role]);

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
            <button className="secondary" onClick={refresh} disabled={pending}>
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
