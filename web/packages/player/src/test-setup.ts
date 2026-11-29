import { cleanup } from '@testing-library/react'
import { afterEach, vi } from 'vitest'
import type { spawnEngine } from './spawn-engine.ts'

afterEach(cleanup)

vi.mock('./spawn-engine.ts', async () => {
  const { expose, wrap } = await import('comlink')
  const { createWorkerApi } = await import('./worker-api.ts')
  const spawn: typeof spawnEngine = () => {
    const { port1, port2 } = new MessageChannel()
    expose(createWorkerApi(), port1)
    return {
      remote: wrap(port2),
      terminate: () => {
        port1.close()
        port2.close()
      },
    }
  }
  return { spawnEngine: spawn }
})

vi.mock('./elk.ts', async () => {
  const { default: ELK } = await import('elkjs/lib/elk.bundled.js')
  return { createElk: () => Object.assign(new ELK(), { terminateWorker: () => {} }) }
})

vi.mock('./graph-canvas.ts', () => {
  const camera = { zoomIn: async () => {}, zoomOut: async () => {}, reset: async () => {} }
  const drawGraph: typeof import('./graph-canvas.ts').drawGraph = () => ({
    getCamera: () => camera,
    kill: () => {},
  })
  return { drawGraph }
})

vi.mock('./grammars.ts', async () => {
  const { createRequire } = await import('node:module')
  const { Language, Parser } = await import('web-tree-sitter')
  const require = createRequire(import.meta.url)
  const files = {
    cpp: 'tree-sitter-cpp/tree-sitter-cpp.wasm',
    python: 'tree-sitter-python/tree-sitter-python.wasm',
  }
  return {
    grammars: files,
    loadGrammar: async (grammar: keyof typeof files) => {
      await Parser.init()
      return Language.load(require.resolve(files[grammar]))
    },
  }
})

if (typeof window !== 'undefined') {
  window.matchMedia = (media: string) =>
    Object.assign(new EventTarget(), {
      matches: false,
      media,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
    })
}

if (typeof Range !== 'undefined') {
  Range.prototype.getClientRects = () => Object.assign([], { item: () => null })
  Range.prototype.getBoundingClientRect = () => new DOMRect()
}

if (typeof Element !== 'undefined') {
  Element.prototype.scrollIntoView = () => {}
}

if (typeof window !== 'undefined') {
  window.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
}
