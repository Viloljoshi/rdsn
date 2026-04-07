import { redirect } from 'next/navigation';

// Root route: redirect to the studies list (protected — auth guard handles /login redirect)
export default function RootPage() {
  redirect('/studies');
}
