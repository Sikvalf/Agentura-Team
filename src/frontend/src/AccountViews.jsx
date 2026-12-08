import React from 'react';
import { request } from './api.js';

const DESTINATIONS = {
  IST: 'Стамбул',
  DXB: 'Дубай',
  BKK: 'Бангкок',
  AYT: 'Анталья',
  BCN: 'Барселона',
  HKT: 'Пхукет',
};

export function destinationName(code) {
  return DESTINATIONS[code] || code;
}

export function Brand() {
  return (
    <div className="brand">
      <span className="brand-mark" aria-hidden="true">
        ↗
      </span>
      <strong>АгенТуры</strong>
    </div>
  );
}

export function SignIn({ admin, allowGuest, onLogin, onGuest }) {
  const [registering, setRegistering] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState('');

  async function submit(event) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    setError('');
    setBusy(true);
    try {
      const result = await request(`/api/v1/auth/${registering ? 'register' : 'login'}`, {
        method: 'POST',
        body: JSON.stringify(Object.fromEntries(fields)),
      });
      onLogin(result.user);
    } catch (error) {
      setError(error.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="auth-layout">
      <section className="auth-intro">
        <Brand />
        <div>
          <h1>{admin ? 'Панель администратора' : 'Спланируйте следующую поездку'}</h1>
          <p>
            {admin
              ? 'Состояние сервиса и последние запуски планировщика.'
              : 'Подберите перелёт и отель, сравните варианты и сохраните поездку в личном кабинете.'}
          </p>
        </div>
        <span>Учебный каталог МФТИ</span>
      </section>
      <section className="auth-content">
        <div className="auth-card">
          <h2>{registering ? 'Создайте аккаунт' : 'Войдите в аккаунт'}</h2>
          <form className="account-form" onSubmit={submit}>
            {registering && (
              <label>
                Имя
                <input name="display_name" autoComplete="name" required maxLength={80} />
              </label>
            )}
            <label>
              Email
              <input type="email" name="email" autoComplete="username" required maxLength={254} />
            </label>
            <label>
              Пароль
              <input
                type="password"
                name="password"
                autoComplete={registering ? 'new-password' : 'current-password'}
                aria-describedby={registering ? 'password-hint' : undefined}
                minLength={registering ? 15 : 1}
                maxLength={128}
                required
              />
            </label>
            {registering && <small id="password-hint">От 15 до 128 символов</small>}
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
            <button className="send" type="submit" disabled={busy}>
              {registering ? 'Создать аккаунт' : 'Войти'}
            </button>
          </form>
          <div className="auth-actions">
            {admin ? (
              <a href="/">К планировщику</a>
            ) : (
              <>
                <button
                  className="text-button"
                  disabled={busy}
                  onClick={() => {
                    setRegistering(!registering);
                    setError('');
                  }}
                >
                  {registering ? 'Уже есть аккаунт' : 'Зарегистрироваться'}
                </button>
                {allowGuest && (
                  <button className="text-button" disabled={busy} onClick={onGuest}>
                    Продолжить как гость
                  </button>
                )}
              </>
            )}
          </div>
        </div>
      </section>
    </main>
  );
}

export function GroupOptions({ groups }) {
  return (
    <>
      <option value="">Без группы</option>
      {groups.map((group) => (
        <option key={group.group_id} value={group.group_id}>
          {destinationName(group.destination)} · {group.group_id}
        </option>
      ))}
    </>
  );
}

export function Profile({ user, onSave }) {
  const [groups, setGroups] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState('');
  const [saved, setSaved] = React.useState(false);

  React.useEffect(() => {
    request('/api/v1/meta')
      .then((data) => setGroups(data.group_details))
      .catch((error) => setError(error.message));
  }, []);

  async function submit(event) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    setError('');
    setSaved(false);
    setBusy(true);
    try {
      const data = await request('/api/v1/profile', {
        method: 'PUT',
        body: JSON.stringify({
          display_name: fields.get('display_name'),
          default_group_id: fields.get('default_group_id') || null,
        }),
      });
      onSave(data.user);
      setSaved(true);
    } catch (error) {
      setError(error.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="standalone-panel">
      <a href="/">← К поездкам</a>
      <h1>Профиль путешественника</h1>
      <form
        className="account-form profile-card"
        onSubmit={submit}
        onChange={() => setSaved(false)}
      >
        <label>
          Имя
          <input name="display_name" defaultValue={user.display_name} maxLength={80} required />
        </label>
        <label>
          Email
          <input value={user.email} readOnly />
        </label>
        {groups && (
          <div className="profile-group">
            <label htmlFor="profile-group">Группа по умолчанию</label>
            <select
              id="profile-group"
              name="default_group_id"
              defaultValue={user.default_group_id || ''}
              aria-describedby="profile-group-hint"
            >
              <GroupOptions groups={groups} />
            </select>
            <small id="profile-group-hint">Будет выбрана в новых поездках.</small>
          </div>
        )}
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        {saved && (
          <p className="form-success" role="status">
            Профиль сохранён
          </p>
        )}
        <button className="send" disabled={busy || !groups}>
          Сохранить профиль
        </button>
      </form>
    </main>
  );
}
