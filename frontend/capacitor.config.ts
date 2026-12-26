import type { CapacitorConfig } from '@capacitor/cli';

const config: CapacitorConfig = {
  appId: 'org.pierrefabre.qserve',
  appName: 'QServe',
  webDir: 'dist',
  android: { allowMixedContent: false },
  server: { androidScheme: 'https' }
};

export default config;
