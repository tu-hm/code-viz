import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './app.tsx'
import { config } from './config.ts'
import type { DevFixture } from './dev-fixture.ts'
import './index.css'

if (import.meta.env.DEV && config.useMsw) {
  const { startMocks } = await import('./mocks/browser.ts')
  await startMocks()
}

let fixture: DevFixture | null = null
if (import.meta.env.DEV) {
  const { devFixture } = await import('./dev-fixture.ts')
  fixture = await devFixture(location.search)
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={new QueryClient()}>
      <App fixture={fixture} />
    </QueryClientProvider>
  </StrictMode>,
)
