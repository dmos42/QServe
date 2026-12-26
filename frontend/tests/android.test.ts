import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const manifest = readFileSync('android/app/src/main/AndroidManifest.xml', 'utf8');
const capacitor = readFileSync('capacitor.config.ts', 'utf8');
const buildGradle = readFileSync('android/app/build.gradle', 'utf8');

describe('Android regulated configuration', () => {
  it('disables system backup and cleartext traffic', () => {
    expect(manifest).toContain('android:allowBackup="false"');
    expect(manifest).toContain('android:usesCleartextTraffic="false"');
    expect(capacitor).toContain('allowMixedContent: false');
    expect(capacitor).toContain("androidScheme: 'https'");
  });

  it('declares camera access as optional hardware', () => {
    expect(manifest).toContain('android.permission.CAMERA');
    expect(manifest).toContain('android:name="android.hardware.camera" android:required="false"');
  });

  it('uses the controlled application identifier', () => {
    expect(capacitor).toContain("appId: 'org.pierrefabre.qserve'");
    expect(buildGradle).toContain('namespace = "org.pierrefabre.qserve"');
    expect(buildGradle).toContain('applicationId "org.pierrefabre.qserve"');
  });
});
