interface PageHeaderProps {
  title: string;
  description?: string;
  action?: React.ReactNode;
  icon?: React.ReactNode;
  /** The actions go under the title at any width they do not fit beside it (the v0.5 prototype's page header). */
  wrap?: boolean;
}

export default function PageHeader({ title, description, action, icon, wrap = false }: PageHeaderProps) {
  return (
    <div className="mb-6 max-md:mb-4">
      {/* Phones: the actions wrap under the title instead of squeezing it into a column. */}
      <div className={`flex items-center justify-between max-md:flex-wrap max-md:gap-3 ${wrap ? 'flex-wrap gap-x-4 gap-y-3' : ''}`}>
        <div className="flex items-center gap-3 max-md:min-w-0">
          {icon && <div className="text-red-600 [&_svg]:stroke-[1.75] max-md:shrink-0">{icon}</div>}
          <div className="max-md:min-w-0">
            <h1 className="text-2xl font-semibold tracking-tight text-ui-text max-md:text-xl">{title}</h1>
            {description && (
              <p className="mt-1 text-sm leading-relaxed text-ui-secondary">{description}</p>
            )}
          </div>
        </div>
        {action && <div className="max-md:max-w-full max-md:[&>.flex]:flex-wrap">{action}</div>}
      </div>
    </div>
  );
}
