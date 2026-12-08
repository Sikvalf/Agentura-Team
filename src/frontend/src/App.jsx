import React from 'react';
import Admin from './Admin.jsx';
import { Brand, GroupOptions, Profile, SignIn, destinationName } from './AccountViews.jsx';
import { request } from './api.js';

const OUTCOMES = {
  recommendation: ['Рекомендация', 'success'],
  info: ['Справка', 'info'],
  clarification: ['Нужно уточнение', 'warning'],
  rejection: ['Нет решения', 'danger'],
  escalation: ['Ручная проверка', 'warning'],
};

const PRICE_ITEMS = { flight: 'Перелёт', hotel: 'Отель', tour: 'Пакетный тур' };

function money(value) {
  return value == null ? '—' : `${new Intl.NumberFormat('ru-RU').format(value)} ₽`;
}

export function ResultCard({ result }) {
  if (!result) {
    return (
      <section className="empty-result">
        <h2>Ваш маршрут</h2>
        <p>После запроса здесь появятся варианты поездки, стоимость и условия.</p>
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
          <h2>{destinationName(result.destination) || 'Ответ по правилам сервиса'}</h2>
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
                <span>{PRICE_ITEMS[name] || name}</span>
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

export function TravelPlanner({ user, onAccount, onLogout, onExpired }) {
  const [meta, setMeta] = React.useState(null);
  const [sessions, setSessions] = React.useState([]);
  const [current, setCurrent] = React.useState(null);
  const [groupId, setGroupId] = React.useState(user?.default_group_id || '');
  const [input, setInput] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState('');
  const messagesRef = React.useRef(null);

  function showError(error) {
    if (error.status === 401 && onExpired) onExpired();
    else setError(error.message);
  }

  async function loadSessions(selectFirst = false) {
    const data = await request('/api/v1/sessions');
    setSessions(data.sessions);
    if (selectFirst && data.sessions[0]) {
      await openSession(data.sessions[0].id);
    }
  }

  React.useEffect(() => {
    request('/api/v1/meta')
      .then((data) => {
        setMeta(data);
        return loadSessions(true);
      })
      .catch(showError);
  }, []);

  React.useEffect(() => {
    const messages = messagesRef.current;
    if (messages) messages.scrollTop = messages.scrollHeight;
  }, [current?.session.id, current?.messages.length, current?.active_run?.status]);

  async function waitForRun(sessionId) {
    for (let attempt = 0; attempt < 240; attempt += 1) {
      const state = await request(`/api/v1/sessions/${sessionId}`);
      setCurrent(state);
      if (!['queued', 'running'].includes(state.active_run?.status)) return state;
      await new Promise((resolve) => setTimeout(resolve, 1000));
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
      showError(error);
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
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  async function openSession(id) {
    setError('');
    setBusy(true);
    try {
      const state = await request(`/api/v1/sessions/${id}`);
      setCurrent(state);
      setGroupId(state.group_id || '');
      if (['queued', 'running'].includes(state.active_run?.status)) {
        await waitForRun(id);
        await loadSessions();
      }
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  const groups = meta?.group_details || [];
  const active = ['queued', 'running'].includes(current?.active_run?.status);

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <Brand />
        <button
          className="new-trip"
          disabled={busy}
          onClick={() => {
            setCurrent(null);
            setGroupId(user?.default_group_id || '');
            setInput('');
            setError('');
          }}
        >
          + Новая поездка
        </button>
        <span className="side-label">Мои поездки</span>
        <nav className="session-list" aria-label="Мои поездки">
          {sessions.map((item) => (
            <button
              key={item.id}
              className={current?.session.id === item.id ? 'active' : ''}
              disabled={busy}
              onClick={() => openSession(item.id)}
            >
              <span>{item.title}</span>
              <small>{item.group_id || 'Без группы'}</small>
            </button>
          ))}
          {!sessions.length && <p className="muted">Сохранённых поездок пока нет</p>}
        </nav>
        <div className="side-foot">
          {user ? (
            <>
              <a href="/profile">
                {user.display_name}
                <small>Профиль путешественника</small>
              </a>
              {user.role === 'admin' && <a href="/admin">Администрирование</a>}
              <button className="text-button" onClick={onLogout}>
                Выйти
              </button>
            </>
          ) : (
            <button className="text-button" onClick={onAccount}>
              Войти в аккаунт
            </button>
          )}
        </div>
      </aside>

      <main className="main-panel">
        <header className="topbar">
          <div>
            <h1>Планировщик поездок</h1>
            <p>Подбор перелётов и отелей по учебному каталогу МФТИ.</p>
          </div>
          <div className="group-picker">
            <label htmlFor="planner-group">Группа</label>
            <select
              id="planner-group"
              value={groupId}
              onChange={(event) => changeGroup(event.target.value)}
              disabled={busy || !meta}
            >
              <GroupOptions groups={groups} />
            </select>
          </div>
        </header>

        <div className="content-grid">
          <section className="chat-panel" aria-label="Обсуждение поездки">
            <div className="messages" ref={messagesRef} role="log" aria-live="polite">
              {!current?.messages.length && (
                <div className="welcome">
                  <h2>Куда хотите поехать?</h2>
                  <p>Укажите направление, даты и бюджет или выберите готовую группу.</p>
                  <div className="prompt-list">
                    {(meta?.starter_prompts || []).map((prompt) => (
                      <button key={prompt} disabled={busy} onClick={() => send(prompt)}>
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
                aria-label="Запрос о поездке"
                disabled={busy}
                value={input}
                onChange={(event) => setInput(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && !event.shiftKey) {
                    event.preventDefault();
                    send();
                  }
                }}
                placeholder="Например: нужен Бангкок, багаж обязательно включён…"
                maxLength={12000}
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

export default function App() {
  const [account, setAccount] = React.useState(null);
  const [guest, setGuest] = React.useState(false);
  const [error, setError] = React.useState('');
  const path = window.location.pathname.replace(/\/+$/, '') || '/';

  async function loadAccount() {
    setError('');
    try {
      setAccount(await request('/api/v1/auth/me'));
    } catch (error) {
      setError(error.message);
    }
  }

  React.useEffect(() => {
    loadAccount();
  }, []);

  function updateUser(user) {
    setAccount((account) => ({ ...account, user }));
  }

  async function logout() {
    try {
      await request('/api/v1/auth/logout', { method: 'POST' });
      setGuest(false);
      updateUser(null);
    } catch (error) {
      setError(error.message);
    }
  }

  if (!account) {
    return (
      <main className="standalone-panel">
        <Brand />
        {error ? (
          <div role="alert">
            <p>{error}</p>
            <button className="send" onClick={loadAccount}>
              Повторить
            </button>
          </div>
        ) : (
          <p role="status">Загружаем приложение…</p>
        )}
      </main>
    );
  }

  const user = account.user;
  let view;
  if (!user && (path !== '/' || !guest)) {
    view = (
      <SignIn
        admin={path === '/admin'}
        allowGuest={path === '/' && account.guest_trips_enabled}
        onGuest={() => setGuest(true)}
        onLogin={updateUser}
      />
    );
  } else if (path === '/admin') {
    view = <Admin user={user} onLogout={logout} />;
  } else if (path === '/profile') {
    view = <Profile user={user} onSave={updateUser} />;
  } else {
    view = (
      <TravelPlanner
        key={user?.id || 'guest'}
        user={user}
        onAccount={() => setGuest(false)}
        onLogout={logout}
        onExpired={loadAccount}
      />
    );
  }
  return (
    <>
      {view}
      {error && (
        <div className="error-toast" role="alert">
          {error}
          <button onClick={() => setError('')}>Закрыть</button>
        </div>
      )}
    </>
  );
}
