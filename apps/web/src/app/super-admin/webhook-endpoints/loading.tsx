export default function WebhookEndpointsLoading() {
  return (
    <div className="space-y-6 animate-pulse" aria-busy="true" aria-label="Loading webhook endpoints">
      <div className="h-8 w-72 bg-surface-container-highest rounded-lg" />
      <div className="h-16 bg-surface-container-highest rounded-xl" />
      <div className="h-10 bg-surface-container-highest rounded-lg" />
      <div className="h-96 bg-surface-container-highest rounded-xl" />
    </div>
  );
}
