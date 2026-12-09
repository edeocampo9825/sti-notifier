self.addEventListener('push', (event) => {
  const data = event.data
    ? event.data.json()
    : { title: 'STI eLMS Notifier', body: 'You have a new assignment update.', url: 'https://elms.sti.edu' };

  event.waitUntil(
    self.registration.showNotification(data.title, {
      body: data.body,
      icon: 'https://cdn-icons-png.flaticon.com/512/2997/2997322.png',
      badge: 'https://cdn-icons-png.flaticon.com/512/2997/2997322.png',
      data: { url: data.url || 'https://elms.sti.edu' }
    })
  );
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  event.waitUntil(clients.openWindow(event.notification.data.url || 'https://elms.sti.edu'));
});