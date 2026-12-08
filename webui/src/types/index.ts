// Common types for the Flocks WebUI

/**
 * Session 会话信息
 */
export interface Session {
  id: string;
  slug?: string;
  projectID: string;
  projectName?: string;
  effectiveProjectID?: string;
  directory: string;
  parentID?: string;
  summary?: SessionSummary;
  title: string;
  version?: string;
  time: SessionTime;
  permission?: PermissionRule[];
  revert?: SessionRevert;
  /** Session category: 'user' | 'workflow' | 'task' | 'entity-config' | ... */
  category?: string;
  /** Messaging channel bound to this session, when it originated from IM. */
  channelID?: string;
  /** Conversation type reported by the messaging channel binding. */
  channelChatType?: 'direct' | 'group' | 'channel';
  status?: 'active' | 'archived';
  provider?: string;
  model?: string;
  model_pinned?: boolean;
  /** Runtime provider failover is enabled only after an explicit WebUI selection. */
  model_auto?: boolean;
  ownerUserID?: string;
  ownerUsername?: string;
  canWrite?: boolean;
  canDelete?: boolean;
  isShared?: boolean;
  goal?: SessionGoalState | null;
}

export interface SessionGoalState {
  // 'cleared' only arrives as an event: replaying from an earlier message dropped the goal.
  status: 'active' | 'completed' | 'blocked' | 'paused' | 'cleared';
  objective: string;
  reason?: string | null;
}

export interface SessionTime {
  created: number;
  updated: number;
  compacting?: number;
  archived?: number;
}

export interface SessionSummary {
  title?: string;
  diffs?: FileDiff[];
}

export interface SessionRevert {
  messageID: string;
  snapshotID?: string;
}

export interface FileDiff {
  file: string;
  before: string;
  after: string;
  additions: number;
  deletions: number;
}

export interface PermissionRule {
  permission: string;
  action: 'allow' | 'deny';
  pattern: string;
}

/**
 * Message 消息信息
 */
export interface Message {
  id: string;
  sessionID: string;
  role: 'user' | 'assistant' | 'system';
  parts: MessagePart[];
  agent?: string;
  model?: string;
  timestamp: number;
  // 用户消息特有字段
  system?: string;
  tools?: Record<string, boolean>;
  // 助手消息特有字段
  parentID?: string;
  modelID?: string;
  providerID?: string;
  cost?: number;
  tokens?: TokenUsage;
  finish?: string;
  error?: MessageError;
  /** Archived by compaction (soft-deleted, still visible in collapsed UI) */
  compacted?: boolean;
}

export interface TokenUsage {
  input: number;
  output: number;
  reasoning?: number;
  cache?: {
    read: number;
    write: number;
    /** False means unknown; null/absent identifies historical records. */
    reported?: boolean | null;
  };
}

export interface MessageError {
  code: string;
  message: string;
}

/**
 * MessagePart 消息部分
 */
export interface MessagePart {
  id: string;
  messageID?: string;
  sessionID?: string;
  type: 'text' | 'tool' | 'file' | 'reasoning' | 'toolCall' | 'toolResult' | 'thinking' | 'image' | 'step-start' | 'step-finish';
  // Text part
  text?: string;
  synthetic?: boolean;
  ignored?: boolean;
  metadata?: Record<string, any>;
  // Tool part
  tool?: string;
  callID?: string;
  state?: ToolState;
  // File part
  mime?: string;
  filename?: string;
  url?: string;
  resourceID?: string;
  // Legacy support
  toolCall?: ToolCall;
  toolResult?: ToolResult;
  thinking?: string;
  time?: {
    start: number;
    end?: number;
    compacted?: number;
  };
  image?: {
    url: string;
    alt?: string;
  };
}

export interface ToolState {
  status: 'pending' | 'running' | 'completed' | 'error';
  input?: Record<string, any>;
  output?: any;
  error?: string;
  title?: string;
  metadata?: Record<string, any>;
  attachments?: Array<{
    id: string;
    resourceID?: string;
    type?: 'file';
    mime?: string;
    filename?: string;
    size?: number;
    modifiedAt?: number;
    origin?: string;
    source?: { root?: string; path?: string };
  }>;
  time?: {
    start: number;
    end?: number;
  };
}

export interface ToolCall {
  id: string;
  name: string;
  params: Record<string, any>;
}

export interface ToolResult {
  id: string;
  success: boolean;
  output?: any;
  error?: string;
}

export interface Provider {
  providerId: string;
  name: string;
  description?: string;
  configured: boolean;
  available: boolean;
  models: string[];
}

export interface Model {
  modelID: string;
  providerID: string;
  name: string;
  description?: string;
  capabilities: string[];
  contextWindow?: number;
  maxOutput?: number;
  pricing?: any;
  hidden: boolean;
}

export interface ToolParameter {
  name: string;
  type: string;
  description: string;
  required: boolean;
  default?: any;
  enum?: string[];
}

export type ToolSource = 'builtin' | 'mcp' | 'api' | 'device' | 'custom' | 'plugin_py' | 'plugin_yaml';

export interface Tool {
  group_readonly?: boolean;
  group?: string | null;
  name: string;
  description: string;
  description_cn?: string;
  category: string;
  source: ToolSource;
  source_name?: string;
  parameters: ToolParameter[];
  parameters_count?: number;
  enabled: boolean;
  /** Factory default from the YAML/registration source (no overlay applied). */
  enabled_default?: boolean;
  /** True when a user setting is recorded in flocks.json `tool_settings`. */
  enabled_customized?: boolean;
  /**
   * Enabled flag of the API service that gates this tool; null or absent when
   * no service does. While false the tool cannot be switched on by itself.
   */
  service_enabled?: boolean | null;
  /**
   * integration_type of that service, as the API service list reports it.
   * 'device' means it is managed on the Device Integration page and is not
   * listed on the API tab, whatever `source` says.
   */
  service_integration_type?: string | null;
  requires_confirmation: boolean;
}

export interface MCPServer {
  group_readonly?: boolean;
  group?: string | null;
  name: string;
  url?: string;
  status: 'connected' | 'disconnected' | 'error' | 'connecting' | 'failed' | 'needs_auth' | 'disabled';
  tools: string[];
  resources: string[];
  error?: string;
  connected_at?: number;
  tools_count?: number;
  resources_count?: number;
  metadata?: Record<string, any>;
}

export interface APIServiceSummary {
  /** True only for fixed definitions, not configured service instances. */
  group_readonly?: boolean;
  group?: string | null;
  id: string;
  name: string;
  /** Provider/service version, e.g. "9.2", sourced from _provider.yaml */
  version?: string;
  enabled: boolean;
  status: string;
  message?: string;
  latency_ms?: number;
  checked_at?: number;
  tool_count: number;
  description?: string;
  description_cn?: string;
  builtin?: boolean;
  verify_ssl: boolean;
  /** "device" for security device APIs (set via integration_type in _provider.yaml) */
  integration_type?: string;
  /** Manufacturer key from _provider.yaml `vendor` field
   *  (e.g. "threatbook", "qianxin", "sangfor", "qingteng"). */
  vendor?: string;
}

export interface APIServiceCredentialField {
  key: string;
  label: string;
  description?: string;
  storage: 'config' | 'secret';
  sensitive: boolean;
  required: boolean;
  input_type: 'text' | 'password' | 'url' | string;
  config_key: string;
  secret_id?: string;
  default_value?: string;
  internal?: boolean;
}

export interface APIServiceMetadata {
  group_readonly?: boolean;
  group?: string | null;
  name: string;
  version?: string;
  description?: string;
  description_cn?: string;
  author?: string;
  category?: string;
  authentication?: any;
  dependencies?: string[];
  apis?: Array<{ name: string; endpoint?: string; method?: string; description: string }>;
  rate_limits?: any;
  tags?: string[];
  base_url?: string;
  docs_url?: string;
  credential_schema?: APIServiceCredentialField[];
  verify_ssl?: boolean;
}

export type CustomDeviceAccessMode = 'api' | 'webcli' | 'workflow';

export interface MCPServerConfig {
  group?: string | null;
  type: 'stdio' | 'sse';
  url?: string;
  command?: string | string[];
  args?: string[];
  transport?: 'auto' | 'sse' | 'http';
  headers?: Record<string, string>;
  auth?: {
    type?: string;
    scheme?: 'bearer' | string;
    location?: 'header' | 'query';
    param_name?: string;
    value?: string;
    secret_id?: string;
  } | null;
  oauth?: boolean | Record<string, any> | null;
}

export interface MCPServerDetail {
  group_readonly?: boolean;
  group?: string | null;
  name: string;
  status: {
    status: string;
    error?: string;
    connected_at?: number;
    tools_count: number;
    resources_count: number;
    metadata?: Record<string, any>;
  };
  tools: MCPToolDef[];
  resources: MCPResourceDef[];
  server_version?: string;
  protocol_version?: string;
  /** 配置（与添加 MCP 表单一致，用于详情展示） */
  config?: MCPServerConfig | null;
}

export interface MCPToolDef {
  name: string;
  description?: string;
  input_schema?: Record<string, any>;
}

export interface MCPResourceDef {
  name: string;
  uri: string;
  description?: string;
  mime_type?: string;
  server: string;
}

export interface MCPCredentials {
  secret_id?: string;
  api_key_masked?: string;
  has_credential: boolean;
}

export interface MCPCredentialInput {
  secret_id?: string;
  api_key: string;
}

// ==================== MCP Catalog Types ====================

export interface MCPCatalogEnvVar {
  required: boolean;
  description: string;
  default?: string;
  secret: boolean;
}

export interface MCPCatalogInstall {
  pip?: string;
  npx?: string;
  command?: string[];
  local_command?: string[];
  note?: string;
}

export interface MCPCatalogEntry {
  group_readonly?: boolean;
  group?: string | null;
  id: string;
  name: string;
  description: string;
  description_cn?: string;
  category: string;
  tool_type: 'mcp' | 'api';
  github: string;
  language: string;
  license: string;
  stars: number;
  transport: string;
  install: MCPCatalogInstall;
  env_vars: Record<string, MCPCatalogEnvVar>;
  system_deps: string[];
  tags: string[];
  official: boolean;
  requires_auth: boolean;
}

export interface MCPCatalogCategory {
  label: string;
  description: string;
}

export interface MCPCatalogStats {
  version: string;
  total_servers: number;
  total_categories: number;
  official_servers: number;
  requires_auth: number;
  by_category: Record<string, number>;
  by_language: Record<string, number>;
}

export interface ProviderCredentials {
  secret_id?: string | null;
  /**
   * Raw API key returned only by the admin-only reveal endpoint. Ordinary LLM
   * and API-service credential reads return null and expose only masked values.
   */
  api_key?: string | null;
  api_key_masked?: string | null;
  secret?: string | null;
  secret_masked?: string | null;
  base_url?: string | null;
  username?: string | null;
  /** Sensitive entries are masked on reads and must not be resubmitted unchanged. */
  fields?: Record<string, string | undefined>;
  secret_ids?: Record<string, string>;
  has_credential: boolean;
  /** LLM providers: false when certificate checks are off (they are on by default). */
  verify_ssl?: boolean | null;
  /** LLM providers: extra trusted CA, as PEM text or a path on the server. */
  ca_cert?: string | null;
  /** Whether this provider's client follows `verify_ssl` / `ca_cert`. */
  tls_configurable?: boolean;
}

/** SSL settings of an LLM provider in a request; omitted ones stay as saved. */
export interface ProviderTlsInput {
  verify_ssl?: boolean;
  /** PEM text or an absolute path on the server; empty removes it. */
  ca_cert?: string;
}

/** What a connection check sends: unsaved form values in place of the saved ones. */
export interface ProviderConnectionInput extends ProviderTlsInput {
  api_key?: string;
  base_url?: string;
}

export interface ProviderCredentialInput extends ProviderTlsInput {
  secret_id?: string;
  api_key?: string;
  secret?: string;
  base_url?: string;
  username?: string;
  fields?: Record<string, string | undefined>;
  provider_name?: string;
  skip_catalog_bootstrap?: boolean;
}

export interface DiscoveredModel {
  id: string;
  name: string;
  already_added: boolean;
  selectable: boolean;
  unavailable_reason?: string;
  context_window?: number;
  max_output_tokens?: number;
  supports_vision?: boolean;
  supports_tools?: boolean;
  supports_reasoning?: boolean;
  supports_streaming?: boolean;
}

export interface ModelDiscoveryResult {
  source: 'api' | 'catalog' | 'none';
  status: 'success' | 'fallback' | 'error';
  code: string;
  message: string;
  fetched_at: string;
  truncated: boolean;
  models: DiscoveredModel[];
}

export type ModelImportInput = Pick<DiscoveredModel, 'id' | 'name' | 'context_window' | 'max_output_tokens' | 'supports_vision' | 'supports_tools' | 'supports_reasoning' | 'supports_streaming'>;

export interface ModelImportResult {
  added: string[];
  skipped: string[];
  failed: { id: string; error: string }[];
}

export interface InventoryModelInput extends Omit<ModelImportInput, 'context_window' | 'max_output_tokens'> {
  context_window?: number | null;
  max_output_tokens?: number | null;
  enabled: boolean;
  edited?: boolean;
}

export interface ModelInventoryDraft {
  models: InventoryModelInput[];
  deleted: string[];
}

// ==================== Model Management V2 Types ====================

/** Provider info from backend (Flocks-compatible format) */
export interface ProviderInfoV2 {
  id: string;
  name: string;
  source: string;
  env: string[];
  key: string | null;
  /** True only when the runtime has the credentials required by this provider. */
  configured?: boolean;
  options: Record<string, any>;
  models: Record<string, ProviderModelInfo>;
  // Derived on frontend
  modelCount?: number;
  category?: ProviderCategory;
}

export interface ProviderModelInfo {
  id: string;
  name: string;
  providerID: string;
  attachment: boolean;
  reasoning: boolean;
  temperature: boolean;
  tool_call: boolean;
  limit: { context: number; output: number };
  options?: Record<string, any>;
}

export type ProviderCategory = 'connected' | 'chinese' | 'international' | 'local';

/** V2 Model Definition from /api/model/v2/definitions */
export interface ModelDefinitionV2 {
  id: string;
  name: string;
  provider_id: string;
  family?: string;
  model_type: string;
  status: string;
  /** 'customizable' = user-added (deletable); 'predefined' = catalog/SDK model */
  fetch_from?: 'predefined' | 'customizable';
  capabilities: ModelCapabilitiesV2;
  limits?: ModelLimitsV2;
  pricing?: PriceConfigV2;
  parameter_rules?: ParameterRuleV2[];
  release_date?: string;
}

export interface ModelCapabilitiesV2 {
  features: string[];
  modalities?: { input: string[]; output: string[] };
  supports_streaming: boolean;
  supports_tools: boolean;
  supports_vision?: boolean;
  supports_reasoning?: boolean;
  supports_temperature?: boolean;
  supports_json_mode?: boolean;
  supports_structured_output?: boolean;
}

export interface ModelLimitsV2 {
  context_window: number;
  max_input_tokens?: number;
  max_output_tokens: number;
}

export interface PriceTierV2 {
  max_input_tokens: number | null;
  input: number;
  output: number;
  cache_read?: number | null;
  cache_write?: number | null;
}

export interface PriceConfigV2 {
  input: number;
  output: number;
  cache_read?: number | null;
  cache_write?: number | null;
  unit: number;
  currency: string;
  tiers?: PriceTierV2[];
  price_version?: string | null;
}

export interface ParameterRuleV2 {
  name: string;
  label: string;
  type: string;
  default?: any;
  min?: number;
  max?: number;
  options?: string[];
  help_text?: string;
}

/** Default model config from /api/default-model */
export interface DefaultModelConfig {
  model_type: string;
  provider_id: string;
  model_id: string;
}

export interface FallbackModelRef {
  provider_id: string;
  model_id: string;
}

export interface FallbackModelsConfig {
  fallback_providers: FallbackModelRef[];
}

/** Usage summary from /api/usage/summary */
export interface UsageStats {
  summary: {
    total_tokens: number;
    total_input_tokens: number;
    total_output_tokens: number;
    total_cost: number;
    total_requests: number;
    currency: string;
    cost_by_currency: { currency: string; total_cost: number }[];
    total_cache_read_tokens?: number;
    total_cache_write_tokens?: number;
    /** Requests whose provider reported cache usage; the rest did not say or predate tracking. */
    cache_reported_requests?: number;
    /** Cache reads and input tokens of those requests: the cache hit rate is reads / input. */
    cache_reported_read_tokens?: number;
    cache_reported_input_tokens?: number;
  };
  by_provider: {
    provider_id: string;
    total_tokens: number;
    total_cost: number;
    request_count: number;
    currency: string;
    cost_by_currency: { currency: string; total_cost: number }[];
  }[];
  by_model: {
    provider_id: string;
    model_id: string;
    total_tokens: number;
    total_cost: number;
    request_count: number;
    currency: string;
    cost_by_currency: { currency: string; total_cost: number }[];
  }[];
  daily: {
    date: string;
    total_tokens: number;
    total_cost: number;
    request_count: number;
    currency: string;
    cost_by_currency: { currency: string; total_cost: number }[];
  }[];
  /** The one-time count of older history is still running: the totals may still grow. */
  backfill_running?: boolean;
}

/** Custom provider creation */
export interface CustomProviderCreate extends ProviderTlsInput {
  name: string;
  base_url: string;
  api_key?: string;
  description?: string;
  skip_catalog_bootstrap?: boolean;
}

export interface CustomProviderInfo {
  id: string;
  name: string;
  base_url: string;
  description?: string;
  created_at: string;
}

/** Custom model creation */
export interface CustomModelCreate {
  model_id: string;
  name: string;
  context_window?: number;
  max_output_tokens?: number;
  supports_vision?: boolean;
  supports_tools?: boolean;
  supports_streaming?: boolean;
  supports_reasoning?: boolean;
  input_price?: number;
  output_price?: number;
  cache_read_price?: number | null;
  currency?: string;
}

export interface CustomModelInfo {
  id: string;
  provider_id: string;
  model_id: string;
  name: string;
  context_window: number;
  max_output_tokens: number;
  supports_vision: boolean;
  supports_tools: boolean;
  supports_streaming: boolean;
  supports_reasoning: boolean;
  input_price: number;
  output_price: number;
  cache_read_price?: number | null;
  currency: string;
  created_at: string;
}

/** Model setting (enable/disable + params) */
export interface ModelSettingV2 {
  provider_id: string;
  model_id: string;
  enabled: boolean;
  credential_id?: string;
  default_parameters: Record<string, any>;
  /** The reasoning-effort choice the model offers (GET only); null when it takes no effort level. */
  reasoning_effort_options?: ReasoningEffortOptions | null;
}

/** Reasoning-effort levels (minimal … max) a model maps to its provider's values. */
export interface ReasoningEffortOptions {
  /** The levels the model supports, lowest first. */
  levels: string[];
  /** The model's own setting; null when it follows the global default. */
  configured: string | null;
  /** The level a model without its own setting uses (the global default, fitted to this model). */
  default: string | null;
  /** The level requests use now; null when the model's extra_body fixes it. */
  effective: string | null;
  /** Whether the level still changes requests with the reasoning switch off. */
  applies_when_off?: boolean;
  /** The model's own extra_body sets a reasoning_effort every request sends, whatever is chosen here. */
  pinned_by_extra_body?: boolean;
  /** That extra_body value (null when it is empty). */
  extra_body_effort?: string | null;
  /** The model's reasoning switch is off; the level then changes requests only if applies_when_off. */
  reasoning_off?: boolean;
}

// ==================== Provider Catalog Types ====================

/** Provider catalog entry from /api/provider/catalog */
export interface CatalogProvider {
  id: string;
  name: string;
  description: string | null;
  credential_schemas: CatalogCredentialSchema[];
  env_vars: string[];
  default_base_url: string | null;
  model_count: number;
  models: CatalogModel[];
  allow_multiple?: boolean;
  /** Whether the add dialog offers the SSL certificate settings. */
  tls_configurable?: boolean;
}

export interface CatalogCredentialSchema {
  auth_method: string;
  fields: CatalogCredentialField[];
}

export interface CatalogCredentialField {
  name: string;
  label: string;
  type: 'text' | 'secret' | 'select';
  required: boolean;
  placeholder?: string;
  help_text?: string;
  options?: { label: string; value: string }[];
}

export interface CatalogModel {
  id: string;
  name: string;
  family?: string;
  model_type: string;
  status: string;
  capabilities: {
    supports_tools: boolean;
    supports_vision: boolean;
    supports_reasoning: boolean;
    supports_streaming: boolean;
  };
  limits?: {
    context_window: number;
    max_input_tokens?: number;
    max_output_tokens: number;
  };
  pricing?: Omit<PriceConfigV2, 'unit'> & { unit?: number };
}

export interface Config {
  [key: string]: any;
}

export interface Permission {
  id: string;
  permission: string;
  action: 'allow' | 'deny';
  pattern: string;
  createdAt: number;
}

// View types
export type ViewType = 'card' | 'table';
export type Status = 'success' | 'error' | 'loading' | 'idle';
