import React from 'react';

const OUTCOMES = {
  recommendation: ['Рекомендация', 'success'],
  info: ['Справка', 'info'],
  clarification: ['Нужно уточнение', 'warning'],
  rejection: ['Нет решения', 'danger'],
  escalation: ['Ручная проверка', 'warning'],
};

async function request(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(options.method && options.method !== 'GET'
        ? { 'Idempotency-Key': crypto.randomUUID() }
        : {}),
      ...options.headers,
    },
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error?.message || 'Не удалось выполнить запрос');
  }
  return data;
}

function money(value) {
  return value == null ? '—' : `${new Intl.NumberFormat('ru-RU').format(value)} ₽`;
}

export function ResultCard({ result }) {
  if (!result) {
    return (
      <section className="empty-result">
        <span className="eyebrow">Результат</span>
        <h2>Здесь появится решение</h2>
        <p>
          ID перелёта и отеля, стоимость, правила и ограничения будут показаны без скрытых расчётов.
        </p>
      </section>
    );
  }
  const [label, tone] = result.budget_condition
    ? ['Условная рекомендация', 'warning']
    : OUTCOMES[result.outcome_type] || [result.outcome_type, 'info'];
  const ids = [
    [
      result.recommended_tour_id ? 'Перелёт для сравнения' : 'Перелёт',
      result.recommended_flight_id,
    ],
    [result.recommended_tour_id ? 'Отель для сравнения' : 'Отель', result.recommended_hotel_id],
    ['Тур', result.recommended_tour_id],
    ['Отель в туре', result.tour_hotel_id],
  ].filter(([, value]) => value);
  return (
    <section className="result-card">
      <div className="result-heading">
        <div>
          <span className="eyebrow">Результат агента</span>
          <h2>{result.destination || 'Ответ по правилам сервиса'}</h2>
        </div>
        <span className={`status ${tone}`}>{label}</span>
      </div>
      <p className="rationale">{result.decision_rationale || result.answer}</p>
      {result.start_date && result.end_date && (
        <p className="rationale">
          {result.start_date} — {result.end_date}
        </p>
      )}
      {result.estimated_total_price_rub != null && (
        <div className="price-block">
          <span>
            {result.budget_condition
              ? 'Цена при повышении бюджета'
              : result.price_is_partial
                ? 'Известная часть стоимости'
                : 'Оценка стоимости'}
          </span>
          <strong>{money(result.estimated_total_price_rub)}</strong>
        </div>
      )}
      {ids.length > 0 && (
        <div className="entity-grid">
          {ids.map(([name, value]) => (
            <div className="entity" key={name}>
              <span>{name}</span>
              <strong>{value}</strong>
            </div>
          ))}
        </div>
      )}
      {Object.keys(result.price_breakdown || {}).length > 0 && (
        <details open>
          <summary>Как посчитана стоимость</summary>
          <div className="breakdown">
            {Object.entries(result.price_breakdown).map(([name, value]) => (
              <div key={name}>
                <span>{name}</span>
                <strong>{money(value)}</strong>
              </div>
            ))}
          </div>
        </details>
      )}
      {result.issues?.length > 0 && (
        <div className="issues">
          <strong>Ограничения и неопределённости</strong>
          <ul>
            {result.issues.map((issue) => (
              <li key={issue}>{issue}</li>
            ))}
          </ul>
        </div>
      )}
      {result.applied_rules?.length > 0 && (
        <div className="rule-list">
          {result.applied_rules.map((rule) => (
            <code key={rule}>{rule}</code>
          ))}
        </div>
      )}
      {result.sources?.length > 0 && (
        <details open>
          <summary>Источники ответа</summary>
          <ol className="sources">
            {result.sources.map((source) => (
              <li key={`${source.document}-${source.text}`}>
                <strong>{source.document}</strong>
                <span>{source.section}</span>
                <p>{source.text}</p>
              </li>
            ))}
          </ol>
        </details>
      )}
    </section>
  );
}

export default function App() {
  const [meta, setMeta] = React.useState(null);
  const [sessions, setSessions] = React.useState([]);
  const [current, setCurrent] = React.useState(null);
  const [groupId, setGroupId] = React.useState('G-0001');
  const [input, setInput] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState('');

  async function loadSessions(selectFirst = false) {
    const data = await request('/api/v1/sessions');
    setSessions(data.sessions);
    if (selectFirst && data.sessions[0]) {
      const state = await request(`/api/v1/sessions/${data.sessions[0].id}`);
      setCurrent(state);
      setGroupId(state.group_id || '');
    }
  }

  React.useEffect(() => {
    request('/api/v1/meta')
      .then((data) => {
        setMeta(data);
        return loadSessions(true);
      })
      .catch((error) => setError(error.message));
  }, []);

  async function waitForRun(sessionId) {
    for (let attempt = 0; attempt < 240; attempt += 1) {
      const state = await request(`/api/v1/sessions/${sessionId}`);
      setCurrent(state);
      if (!['queued', 'running'].includes(state.active_run?.status)) return state;
      await new Promise((resolve) => setTimeout(resolve, 150));
    }
    throw new Error('Выполнение занимает слишком много времени');
  }

  async function send(text = input) {
    if (!text.trim() || busy) return;
    setBusy(true);
    setError('');
    try {
      let state = current;
      if (!state) {
        state = await request('/api/v1/sessions', {
          method: 'POST',
          body: JSON.stringify({ group_id: groupId || null }),
        });
        setCurrent(state);
      }
      await request(`/api/v1/sessions/${state.session.id}/messages`, {
        method: 'POST',
        body: JSON.stringify({ text, group_id: groupId || null }),
      });
      setInput('');
      await waitForRun(state.session.id);
      await loadSessions();
    } catch (error) {
      setError(error.message);
    } finally {
      setBusy(false);
    }
  }

  async function changeGroup(value) {
    setGroupId(value);
    if (!current || (current.group_id || '') === value) return;
    setBusy(true);
    try {
      const state = await request(`/api/v1/sessions/${current.session.id}/group`, {
        method: 'PATCH',
        body: JSON.stringify({ group_id: value || null }),
      });
      setCurrent(state);
      await loadSessions();
    } catch (error) {
      setGroupId(current.group_id || '');
      setError(error.message);
    } finally {
      setBusy(false);
    }
  }

  async function chooseSession(id) {
    setError('');
    const state = await request(`/api/v1/sessions/${id}`);
    setCurrent(state);
    setGroupId(state.group_id || '');
  }

  const groups = meta?.group_details || [];
  const active = ['queued', 'running'].includes(current?.active_run?.status);

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark">А</span>
          <div>
            <strong>Агентура</strong>
            <small>Travel planning · МФТИ</small>
          </div>
        </div>
        <button
          className="new-trip"
          disabled={busy}
          onClick={() => {
            setCurrent(null);
            setInput('');
            setError('');
          }}
        >
          + Новый запрос
        </button>
        <span className="side-label">История</span>
        <nav className="session-list">
          {sessions.map((item) => (
            <button
              key={item.id}
              className={current?.session.id === item.id ? 'active' : ''}
              disabled={busy}
              onClick={() => chooseSession(item.id)}
            >
              <span>{item.title}</span>
              <small>{item.group_id || 'Без группы'}</small>
            </button>
          ))}
          {!sessions.length && <p className="muted">Пока нет сохранённых запросов</p>}
        </nav>
        <div className="side-foot">
          <span className="pulse" />{' '}
          {meta?.llm_configured ? 'Разбор запроса · GigaChat' : 'Разбор запроса · локальный'}
        </div>
      </aside>

      <main className="main-panel">
        <header className="topbar">
          <div>
            <span className="eyebrow">Учебный travel-агент</span>
            <h1>От запроса к проверяемому решению</h1>
          </div>
          <label className="group-picker">
            Группа
            <select
              value={groupId}
              onChange={(event) => changeGroup(event.target.value)}
              disabled={busy}
            >
              <option value="">Не выбрана</option>
              {groups.map((group) => (
                <option key={group.group_id} value={group.group_id}>
                  {group.group_id} · {group.destination}
                </option>
              ))}
            </select>
          </label>
        </header>

        <div className="content-grid">
          <section className="chat-panel">
            <div className="messages">
              {!current?.messages.length && (
                <div className="welcome">
                  <span className="eyebrow">Начните с готового сценария</span>
                  <h2>Что нужно подобрать?</h2>
                  <p>
                    Выберите группу и отправьте запрос. Для справочных вопросов группа не нужна.
                  </p>
                  <div className="prompt-list">
                    {(meta?.starter_prompts || []).map((prompt) => (
                      <button key={prompt} onClick={() => send(prompt)}>
                        {prompt}
                        <span>↗</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {current?.messages.map((message) => (
                <article key={message.id} className={`message ${message.role}`}>
                  <span>{message.role === 'user' ? 'Вы' : 'Агент'}</span>
                  <p>{message.text}</p>
                </article>
              ))}
              {active && (
                <div className="working">
                  <span className="spinner" />
                  {current.active_run.description}
                </div>
              )}
            </div>
            <div className="composer">
              <textarea
                value={input}
                onChange={(event) => setInput(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && !event.shiftKey) {
                    event.preventDefault();
                    send();
                  }
                }}
                placeholder="Например: нужен Бангкок, багаж обязательно включён…"
                rows={3}
              />
              <div className="composer-foot">
                <small>Enter — отправить · Shift+Enter — новая строка</small>
                <button className="send" disabled={busy || !input.trim()} onClick={() => send()}>
                  {busy ? 'Выполняю…' : 'Отправить →'}
                </button>
              </div>
            </div>
          </section>
          <ResultCard result={current?.result} />
        </div>
        {error && (
          <div className="error-toast" role="alert">
            {error}
            <button onClick={() => setError('')}>Закрыть</button>
          </div>
        )}
      </main>
    </div>
  );
}
