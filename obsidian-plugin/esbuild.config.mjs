import esbuild from 'esbuild'

const mode = process.argv[2] ?? 'dev'

if (mode === 'test') {
  // Tests run the engine and format in Node, against a fake vault (and, if AGENT_TODO_TEST_URL is set, a live service).
  await esbuild.build({
    entryPoints: ['test/format.test.ts', 'test/engine.test.ts'],
    outdir: 'test-dist', bundle: true, platform: 'node', format: 'esm', target: 'node20',
    outExtension: { '.js': '.mjs' }, logLevel: 'warning',
  })
} else {
  const ctx = await esbuild.context({
    entryPoints: ['src/main.ts'],
    bundle: true,
    external: ['obsidian', 'electron'],
    format: 'cjs',
    target: 'es2020',
    outfile: 'main.js',
    sourcemap: mode === 'production' ? false : 'inline',
    minify: mode === 'production',
    logLevel: 'info',
  })
  if (mode === 'production') {
    await ctx.rebuild()
    await ctx.dispose()
  } else {
    await ctx.watch()
  }
}
