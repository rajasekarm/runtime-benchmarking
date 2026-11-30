import { build } from './app.js'

await build().listen({ host: '0.0.0.0', port: Number(process.env.PORT ?? 8002) })
