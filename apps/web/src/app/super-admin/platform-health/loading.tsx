export default function PlatformHealthLoading() {
  return (
    <div className="space-y-6 animate-pulse" aria-busy="true" aria-label="Loading platform health">
      <div className="h-8 w-64 bg-surface-container-highest rounded-lg" />
      <div className="h-72 bg-surface-container-highest rounded-xl" />
      <div className="h-64 bg-surface-container-highest rounded-xl" />
    </div>
  );
}
