import { redirect } from 'next/navigation';

// The Edge Package form moved into Configuration (/settings) as its primary
// section. Keep this route working by redirecting any old links/bookmarks.
export default function EdgePackageRedirect() {
  redirect('/settings');
}
