import { createContext, useContext } from 'react'
import type { User } from '../../api/platform'

interface Session {
  user: User
  signOut: () => Promise<void>
  refresh: () => Promise<void>
}

export const SessionContext = createContext<Session | null>(null)

/** The signed-in user. Only available inside <AuthGate>. */
export function useSession(): Session {
  const session = useContext(SessionContext)
  if (!session) throw new Error('useSession must be used inside AuthGate')
  return session
}

