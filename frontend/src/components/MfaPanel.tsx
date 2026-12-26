import { useEffect, useState, type FormEvent } from 'react';
import { apiRequest } from '../lib/api';
import type { SessionManager } from '../lib/session';
import { errorMessage } from '../lib/ui';
import type { Language } from '../i18n';
import type { MfaEnrollment, MfaStatus } from '../types';

interface Props {
  session: SessionManager;
  online: boolean;
  language: Language;
  onVaultInvalidated: () => void;
}

function text(language: Language, fr: string, en: string): string {
  return language === 'fr' ? fr : en;
}

export default function MfaPanel({ session, online, language, onVaultInvalidated }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [status, setStatus] = useState<MfaStatus | null>(null);
  const [enrollment, setEnrollment] = useState<MfaEnrollment | null>(null);
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);

  async function run(action: () => Promise<void>): Promise<void> {
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  }

  async function load(): Promise<void> {
    const result = await session.authorized((token) => apiRequest<MfaStatus>(session.baseUrl, '/api/auth/mfa/status', token));
    setStatus(result);
  }

  useEffect(() => {
    if (online) void run(load);
  }, [online]);

  async function enroll(event: FormEvent): Promise<void> {
    event.preventDefault();
    await run(async () => {
      const result = await session.authorized((token) => apiRequest<MfaEnrollment>(session.baseUrl, '/api/auth/mfa/enroll', token, 'POST', { password }));
      setEnrollment(result);
      setRecoveryCodes([]);
      setPassword('');
    });
  }

  async function enable(event: FormEvent): Promise<void> {
    event.preventDefault();
    await run(async () => {
      const result = await session.authorized((token) => apiRequest<MfaStatus & { recovery_codes: string[] }>(session.baseUrl, '/api/auth/mfa/enable', token, 'POST', { password, code }));
      setStatus(result);
      setRecoveryCodes(result.recovery_codes);
      setEnrollment(null);
      setCode('');
      setPassword('');
    });
  }

  async function disable(event: FormEvent): Promise<void> {
    event.preventDefault();
    await run(async () => {
      await session.authorized((token) => apiRequest<MfaStatus>(session.baseUrl, '/api/auth/mfa/disable', token, 'POST', { password, code }));
      setPassword('');
      setCode('');
      onVaultInvalidated();
    });
  }

  return <div className="panel"><h2>MFA / TOTP</h2><p className="muted">{text(language, 'L’activation révoque les grants hors ligne. Le vault de cet appareil sera effacé après confirmation ; les autres appareils devront se reconnecter avant expiration de leur grant.', 'Enabling revokes offline grants. This device vault will be cleared after confirmation; other devices must reconnect before their grant expires.')}</p>
    {error && <p className="error" role="alert">{error}</p>}
    {status && <p>{text(language, 'Statut', 'Status')}: <strong>{status.enabled ? text(language, 'Activée', 'Enabled') : text(language, 'Non activée', 'Not enabled')}</strong> · {text(language, 'Codes de récupération restants', 'Recovery codes remaining')}: {status.recovery_codes_remaining}</p>}
    {!status?.enabled && !enrollment && <div className="button-row"><form onSubmit={(event) => void enroll(event)}><label>{text(language, 'Mot de passe actuel', 'Current password')}<input type="password" required autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} /></label><button className="secondary" type="submit" disabled={!online || busy}>{text(language, 'Préparer l’enrôlement', 'Start enrollment')}</button></form><button className="secondary" disabled={!online || busy} onClick={() => void run(load)}>{text(language, 'Actualiser', 'Refresh')}</button></div>}
    {enrollment && <div><p>{text(language, 'Scannez ce QR code avec votre application TOTP ou saisissez le secret manuellement.', 'Scan this QR code with your TOTP application or enter the manual secret.')}</p><img className="mfa-qr" src={enrollment.qr_code_data_uri} alt="TOTP enrollment QR code" /><p><code>{enrollment.manual_secret}</code></p><form onSubmit={(event) => void enable(event)}><div className="form-grid"><label>{text(language, 'Mot de passe actuel', 'Current password')}<input type="password" required autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} /></label><label>{text(language, 'Code TOTP à 6 chiffres', '6-digit TOTP code')}<input required inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(event) => setCode(event.target.value)} /></label></div><button type="submit" disabled={!online || busy}>{text(language, 'Activer la MFA', 'Enable MFA')}</button></form></div>}
    {recoveryCodes.length > 0 && <div className="recovery-codes"><h3>{text(language, 'Codes de récupération à usage unique', 'Single-use recovery codes')}</h3><p className="error">{text(language, 'Copiez-les maintenant dans le coffre-fort AQ. Ils ne seront plus affichés.', 'Copy them now into the QA vault. They will not be shown again.')}</p><ul>{recoveryCodes.map((recoveryCode) => <li key={recoveryCode}><code>{recoveryCode}</code></li>)}</ul><button onClick={onVaultInvalidated}>{text(language, 'J’ai sauvegardé les codes ; effacer le vault local', 'I saved the codes; clear the local vault')}</button></div>}
    {status?.enabled && recoveryCodes.length === 0 && <form onSubmit={(event) => void disable(event)}><div className="form-grid"><label>{text(language, 'Mot de passe actuel', 'Current password')}<input type="password" required autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} /></label><label>{text(language, 'Code MFA', 'MFA code')}<input required autoComplete="one-time-code" value={code} onChange={(event) => setCode(event.target.value)} /></label></div><button className="secondary" type="submit" disabled={!online || busy}>{text(language, 'Désactiver la MFA et révoquer les grants', 'Disable MFA and revoke grants')}</button></form>}
  </div>;
}
