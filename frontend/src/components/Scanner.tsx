import { useEffect, useRef, useState } from 'react';
import { BrowserMultiFormatReader, type IScannerControls } from '@zxing/browser';
import { BarcodeFormat, DecodeHintType } from '@zxing/library';

interface ScannerProps {
  opener: HTMLElement | null;
  hint: string;
  errorLabel: string;
  closeLabel: string;
  onScan: (value: string) => void;
  onClose: () => void;
}

export default function Scanner({ opener, hint, errorLabel, closeLabel, onScan, onClose }: ScannerProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const openerRef = useRef<HTMLElement | null>(opener);
  const controlsRef = useRef<IScannerControls | null>(null);
  const callbacks = useRef({ onScan, onClose });
  const [manual, setManual] = useState('');
  const [error, setError] = useState('');
  callbacks.current = { onScan, onClose };

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const focusable = () => Array.from(dialog.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], [tabindex]:not([tabindex="-1"])'));
    focusable()[0]?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        callbacks.current.onClose();
        return;
      }
      if (event.key !== 'Tab') return;
      const items = focusable();
      const first = items[0];
      const last = items[items.length - 1];
      if (!first || !last) return;
      if (event.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      if (openerRef.current?.isConnected) openerRef.current.focus();
    };
  }, []);

  useEffect(() => {
    const hints = new Map<DecodeHintType, unknown>();
    hints.set(DecodeHintType.POSSIBLE_FORMATS, [BarcodeFormat.QR_CODE, BarcodeFormat.DATA_MATRIX, BarcodeFormat.CODE_128]);
    hints.set(DecodeHintType.TRY_HARDER, true);
    const reader = new BrowserMultiFormatReader(hints);
    let active = true;
    if (videoRef.current) {
      reader.decodeFromVideoDevice(undefined, videoRef.current, (result, _error, controls) => {
        controlsRef.current = controls;
        if (active && result) {
          active = false;
          controls.stop();
          callbacks.current.onScan(result.getText());
          callbacks.current.onClose();
        }
      }).catch(() => {
        if (active) setError(errorLabel);
      });
    }
    return () => {
      active = false;
      controlsRef.current?.stop();
    };
  }, [errorLabel]);

  return <div ref={dialogRef} className="scanner" role="dialog" aria-modal="true" aria-label={hint}>
    <video ref={videoRef} muted playsInline aria-label={hint} />
    <p>{hint}</p>
    {error && <p className="error" role="alert">{error}</p>}
    <form onSubmit={(event) => { event.preventDefault(); if (manual.trim()) { onScan(manual.trim()); onClose(); } }}>
      <label>{hint}<input value={manual} onChange={(event) => setManual(event.target.value)} autoFocus /></label>
      <div className="button-row"><button type="submit">{closeLabel === 'Fermer' ? 'Utiliser le code' : 'Use code'}</button><button type="button" className="secondary" onClick={onClose}>{closeLabel}</button></div>
    </form>
  </div>;
}
