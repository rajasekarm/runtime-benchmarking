import { createServer } from 'node:http'
import { handler } from './app.js'

createServer(handler).listen(Number(process.env.PORT ?? 8002), '0.0.0.0')
