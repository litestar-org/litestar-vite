/**
 * Generate ergonomic schema type helpers from hey-api output.
 *
 * This module generates `schemas.ts` which provides cleaner access to
 * request/response types using route names (e.g., FormInput<'api:login'>)
 * instead of verbose hey-api type names (e.g., AccountLoginData['body']).
 */
import fs from "node:fs"
import path from "node:path"

import { writeIfChanged } from "./write-if-changed.js"

const TS_IDENTIFIER_RE = /^[A-Za-z_$][A-Za-z0-9_$]*$/

const TS_RESERVED_WORDS = new Set([
  "any",
  "as",
  "await",
  "boolean",
  "break",
  "case",
  "catch",
  "class",
  "const",
  "continue",
  "debugger",
  "declare",
  "default",
  "delete",
  "do",
  "else",
  "enum",
  "export",
  "extends",
  "false",
  "finally",
  "for",
  "function",
  "if",
  "implements",
  "import",
  "in",
  "instanceof",
  "interface",
  "let",
  "never",
  "new",
  "null",
  "number",
  "package",
  "private",
  "protected",
  "public",
  "return",
  "static",
  "string",
  "super",
  "switch",
  "symbol",
  "this",
  "throw",
  "true",
  "try",
  "type",
  "typeof",
  "unknown",
  "var",
  "void",
  "while",
  "with",
  "yield",
])

function escapeJsonLineSeparators(jsonText: string): string {
  return jsonText.replace(/\u2028/g, "\\u2028").replace(/\u2029/g, "\\u2029")
}

function stringifyTsLiteral(value: string): string {
  return escapeJsonLineSeparators(JSON.stringify(value))
}

function assertValidTypeIdentifier(name: string, source: string): void {
  if (!TS_IDENTIFIER_RE.test(name) || TS_RESERVED_WORDS.has(name)) {
    throw new Error(`litestar-vite: Invalid TypeScript type identifier ${stringifyTsLiteral(name)} in ${source}`)
  }
}

function toImportPath(fromDir: string, targetFile: string): string {
  const relativePath = path.relative(fromDir, targetFile).replace(/\\/g, "/")
  const withoutExtension = relativePath.replace(/\.d\.ts$/, "").replace(/\.ts$/, "")
  if (withoutExtension.startsWith(".")) {
    return withoutExtension
  }
  return `./${withoutExtension}`
}

/**
 * Route metadata from routes.json
 */
interface RouteDefinition {
  uri: string
  methods: string[]
  method: string
  openapi?: boolean
  parameters?: string[]
  parameterTypes?: Record<string, string>
  queryParameters?: Record<string, string>
}

interface RoutesJson {
  routes: Record<string, RouteDefinition>
}

/**
 * Operation mapping (route name -> hey-api type name)
 */
interface OperationMapping {
  routeName: string
  path: string
  method: string
  dataType: string | null
  responsesType: string | null
  errorsType: string | null
}

interface ParsedHeyApiTypes {
  responsesTypes: Set<string>
  errorsTypes: Set<string>
  urlToDataType: Map<string, string>
  methodAndUrlToDataType: Map<string, string>
  urlToDataTypes: Map<string, string[]>
}

/**
 * Parse hey-api types.gen.ts to extract Data and Responses types with their URLs and methods.
 *
 * Looks for patterns like:
 *   export type SomeOperationData = { body: {...}; url: '/api/path'; method?: 'get'; ... }
 *   export type SomeOperationResponses = { 200: {...}; ... }
 *   export type SomeOperationErrors = SomeOperationResponses[400 | 422]
 */
function parseHeyApiTypes(content: string): ParsedHeyApiTypes {
  const responsesTypes = new Set<string>()
  const errorsTypes = new Set<string>()
  const urlToDataType = new Map<string, string>()
  const methodAndUrlToDataType = new Map<string, string>()
  const urlToDataTypes = new Map<string, string[]>()

  for (const { typeName, body } of findExportedDataTypeBlocks(content)) {
    const urlMatch = body.match(/url:\s*['"]([^'"]+)['"]/)
    const url = urlMatch ? urlMatch[1] : null
    if (url) {
      const methodMatch = body.match(/method:\s*['"]([A-Za-z]+)['"]/)
      let method: string | null = methodMatch ? methodMatch[1].toUpperCase() : null

      if (!method) {
        const methodPrefixMatch = typeName.match(/^(Get|Post|Put|Patch|Delete|Head|Options)\b/i)
        if (methodPrefixMatch) {
          method = methodPrefixMatch[1].toUpperCase()
        }
      }

      if (method) {
        methodAndUrlToDataType.set(`${method}:${url}`, typeName)
      }

      const list = urlToDataTypes.get(url) || []
      list.push(typeName)
      urlToDataTypes.set(url, list)

      urlToDataType.set(url, typeName)
    }
  }

  // Match Responses types: export type XxxResponses = { ... }
  const responsesRegex = /export\s+type\s+(\w+Responses)\s*=/g
  for (const match of content.matchAll(responsesRegex)) {
    responsesTypes.add(match[1])
  }

  // Match Errors types: export type XxxErrors = ...
  const errorsRegex = /export\s+type\s+(\w+Errors)\s*=/g
  for (const match of content.matchAll(errorsRegex)) {
    errorsTypes.add(match[1])
  }

  return { responsesTypes, errorsTypes, urlToDataType, methodAndUrlToDataType, urlToDataTypes }
}

function findExportedDataTypeBlocks(content: string): Array<{ typeName: string; body: string }> {
  const blocks: Array<{ typeName: string; body: string }> = []
  const declarationRegex = /export\s+type\s+(\w+Data)\s*=\s*/g

  for (const match of content.matchAll(declarationRegex)) {
    const typeName = match[1]
    const bodyStart = match.index + match[0].length
    const openIndex = content.indexOf("{", bodyStart)
    const nextToken = content.slice(bodyStart, openIndex === -1 ? content.length : openIndex).trim()
    if (openIndex === -1 || nextToken.length > 0) {
      // eslint-disable-next-line no-console
      console.warn(`litestar-vite: Unable to parse hey-api Data type ${typeName}; expected object type`)
      continue
    }

    const closeIndex = findMatchingBrace(content, openIndex)
    if (closeIndex === -1) {
      // eslint-disable-next-line no-console
      console.warn(`litestar-vite: Unable to parse hey-api Data type ${typeName}; unbalanced braces`)
      continue
    }

    blocks.push({ typeName, body: content.slice(openIndex + 1, closeIndex) })
  }

  return blocks
}

function findMatchingBrace(content: string, openIndex: number): number {
  let depth = 0
  let quote: '"' | "'" | "`" | null = null
  let escaped = false
  let lineComment = false
  let blockComment = false

  for (let i = openIndex; i < content.length; i += 1) {
    const char = content[i]
    const next = content[i + 1]

    if (lineComment) {
      if (char === "\n") {
        lineComment = false
      }
      continue
    }

    if (blockComment) {
      if (char === "*" && next === "/") {
        blockComment = false
        i += 1
      }
      continue
    }

    if (quote) {
      if (escaped) {
        escaped = false
      } else if (char === "\\") {
        escaped = true
      } else if (char === quote) {
        quote = null
      }
      continue
    }

    if (char === "/" && next === "/") {
      lineComment = true
      i += 1
      continue
    }

    if (char === "/" && next === "*") {
      blockComment = true
      i += 1
      continue
    }

    if (char === '"' || char === "'" || char === "`") {
      quote = char
      continue
    }

    if (char === "{") {
      depth += 1
      continue
    }

    if (char === "}") {
      depth -= 1
      if (depth === 0) {
        return i
      }
    }
  }

  return -1
}

/**
 * Normalize a route path for matching.
 * Converts Litestar path params to OpenAPI format: {param:type} -> {param}
 */
function normalizePath(routePath: string): string {
  // Remove type constraints from path params: {id:int} -> {id}
  return routePath.replace(/\{([^:}]+):[^}]+\}/g, "{$1}")
}

function findMatchingDataType(routeName: string, routeMethod: string, normalizedPath: string, parsedTypes: ParsedHeyApiTypes): string | null {
  const methodUpper = routeMethod.toUpperCase()

  // 1. Direct method:path match
  const directMatch = parsedTypes.methodAndUrlToDataType.get(`${methodUpper}:${normalizedPath}`)
  if (directMatch) {
    return directMatch
  }

  // 2. Candidate list for URL
  const candidates = parsedTypes.urlToDataTypes.get(normalizedPath)
  if (!candidates || candidates.length === 0) {
    return parsedTypes.urlToDataType.get(normalizedPath) || null
  }

  if (candidates.length === 1) {
    return candidates[0]
  }

  // Disambiguate when multiple Data types share the same URL
  const cleanRouteName = routeName.replace(/[^a-zA-Z0-9]/g, "").toLowerCase()

  let bestCandidate: string | null = null
  let bestScore = -1

  for (const candidate of candidates) {
    let score = 0
    const baseName = candidate.replace(/Data$/, "")
    const cleanCandidate = baseName.replace(/[^a-zA-Z0-9]/g, "").toLowerCase()

    if (cleanCandidate === cleanRouteName) {
      score += 100
    } else if (cleanCandidate.includes(cleanRouteName) || cleanRouteName.includes(cleanCandidate)) {
      score += 50
    }

    if (candidate.toLowerCase().startsWith(methodUpper.toLowerCase())) {
      score += 40
    } else if (methodUpper === "GET" && (candidate.includes("List") || candidate.includes("Get") || candidate.includes("Find") || candidate.includes("Read"))) {
      score += 30
    } else if (methodUpper === "POST" && (candidate.includes("Create") || candidate.includes("Add") || candidate.includes("Post"))) {
      score += 30
    } else if (methodUpper === "PUT" && (candidate.includes("Update") || candidate.includes("Replace") || candidate.includes("Put"))) {
      score += 30
    } else if (methodUpper === "PATCH" && (candidate.includes("Patch") || candidate.includes("Update") || candidate.includes("Modify"))) {
      score += 30
    } else if (methodUpper === "DELETE" && (candidate.includes("Delete") || candidate.includes("Remove") || candidate.includes("Destroy"))) {
      score += 30
    }

    if (score > bestScore) {
      bestScore = score
      bestCandidate = candidate
    }
  }

  return bestCandidate || candidates[0]
}

/**
 * Create operation mappings by matching routes to hey-api types by URL and method.
 */
function createOperationMappings(routes: Record<string, RouteDefinition>, parsedTypes: ParsedHeyApiTypes): OperationMapping[] {
  const mappings: OperationMapping[] = []

  for (const [routeName, route] of Object.entries(routes)) {
    if (route.openapi === false) continue
    const normalizedPath = normalizePath(route.uri)
    const routeMethod = route.method || (route.methods && route.methods[0]) || "GET"

    // Try to find matching Data type by URL and method
    const dataType = findMatchingDataType(routeName, routeMethod, normalizedPath, parsedTypes)

    // Derive Responses and Errors type names from Data type
    let responsesType: string | null = null
    let errorsType: string | null = null

    if (dataType) {
      const baseName = dataType.replace(/Data$/, "")
      const candidateResponses = `${baseName}Responses`
      const candidateErrors = `${baseName}Errors`

      if (parsedTypes.responsesTypes.has(candidateResponses)) {
        responsesType = candidateResponses
      }
      if (parsedTypes.errorsTypes.has(candidateErrors)) {
        errorsType = candidateErrors
      }
    }

    mappings.push({
      routeName,
      path: route.uri,
      method: route.method,
      dataType,
      responsesType,
      errorsType,
    })
  }

  // Sort by route name for deterministic output
  return mappings.toSorted((a, b) => a.routeName.localeCompare(b.routeName))
}

/**
 * Generate schemas.ts content from operation mappings.
 */
function generateSchemasTs(mappings: OperationMapping[], apiTypesImportPath: string): string {
  const serializedImportPath = stringifyTsLiteral(apiTypesImportPath)
  // Filter to only operations with at least dataType or responsesType
  const validMappings = mappings.filter((m) => m.dataType || m.responsesType)

  if (validMappings.length === 0) {
    // No valid mappings - generate minimal file
    return `// AUTO-GENERATED by litestar-vite. Do not edit.
/* eslint-disable */

// Re-export all types from hey-api
export * from ${serializedImportPath}

// No API operations found with matching types.
// Ensure routes have corresponding hey-api Data/Responses types.

/** No operations found */
export type OperationName = never

/** No operation data types */
export interface OperationDataTypes {}

/** No operation response types */
export interface OperationResponseTypes {}

/** Extract request body type - no operations available */
export type FormInput<T extends OperationName> = never

/** Extract response type - no operations available */
export type FormResponse<T extends OperationName, _Status extends number> = never

/** Extract success response - no operations available */
export type SuccessResponse<T extends OperationName> = never
`
  }

  // Collect unique Data and Responses types for import
  const dataTypeImports = [...new Set(validMappings.map((m) => m.dataType).filter(Boolean))] as string[]
  const responsesTypeImports = [...new Set(validMappings.map((m) => m.responsesType).filter(Boolean))] as string[]
  const errorsTypeImports = [...new Set(validMappings.map((m) => m.errorsType).filter(Boolean))] as string[]

  const allImports = [...dataTypeImports, ...responsesTypeImports, ...errorsTypeImports].toSorted()
  for (const typeName of allImports) {
    assertValidTypeIdentifier(typeName, "generated schema imports")
  }

  // Build OperationName union
  const operationNames = validMappings.map((m) => `  | ${stringifyTsLiteral(m.routeName)}`).join("\n")

  // Build OperationDataTypes interface
  const dataTypeEntries = validMappings
    .filter((m) => m.dataType)
    .map((m) => `  ${stringifyTsLiteral(m.routeName)}: ${m.dataType}`)
    .join("\n")

  // Build OperationResponseTypes interface
  const responsesTypeEntries = validMappings
    .filter((m) => m.responsesType)
    .map((m) => `  ${stringifyTsLiteral(m.routeName)}: ${m.responsesType}`)
    .join("\n")

  // Build OperationErrorTypes interface
  const errorsTypeEntries = validMappings.map((m) => `  ${stringifyTsLiteral(m.routeName)}: ${m.errorsType || "never"}`).join("\n")

  return `// AUTO-GENERATED by litestar-vite. Do not edit.
/* eslint-disable */

// Re-export all types from hey-api for direct access
export * from ${serializedImportPath}

// Import specific operation types for mapping
import type {
  ${allImports.join(",\n  ")}
} from ${serializedImportPath}

// ============================================================================
// Operation Name Registry
// ============================================================================

/**
 * All available API operation names.
 * These match the route names from routes.ts for consistency.
 *
 * @example
 * import type { OperationName } from './generated/schemas'
 * const op: OperationName = 'api:login'
 */
export type OperationName =
${operationNames}

/**
 * Mapping of operation names to hey-api Data types.
 * Data types contain body, path, query, and url properties.
 */
export interface OperationDataTypes {
${dataTypeEntries}
}

/**
 * Mapping of operation names to hey-api Responses types.
 * Responses types map status codes to response shapes.
 */
export interface OperationResponseTypes {
${responsesTypeEntries}
}

/**
 * Mapping of operation names to hey-api Error types.
 * Error types represent non-2xx responses.
 */
export interface OperationErrorTypes {
${errorsTypeEntries}
}

// ============================================================================
// Ergonomic Type Helpers
// ============================================================================

/**
 * Extract request body type for an operation.
 * Use this for form data typing.
 *
 * @example
 * import { useForm } from '@inertiajs/react'
 * import type { FormInput } from './generated/schemas'
 *
 * const form = useForm<FormInput<'api:login'>>({
 *   username: '',
 *   password: '',
 * })
 */
export type FormInput<T extends OperationName> =
  T extends keyof OperationDataTypes
    ? 'body' extends keyof OperationDataTypes[T]
      ? OperationDataTypes[T] extends { body?: infer B }
        ? [NonNullable<B>] extends [never]
          ? never
          : NonNullable<B>
        : never
      : never
    : never

/**
 * Extract path parameters type for an operation.
 *
 * @example
 * type BookParams = PathParams<'api:book_detail'>  // { book_id: number }
 */
export type PathParams<T extends OperationName> =
  T extends keyof OperationDataTypes
    ? 'path' extends keyof OperationDataTypes[T]
      ? OperationDataTypes[T] extends { path?: infer P }
        ? [NonNullable<P>] extends [never]
          ? never
          : NonNullable<P>
        : never
      : never
    : never

/**
 * Extract query parameters type for an operation.
 *
 * @example
 * type SearchQuery = QueryParams<'api:books'>  // { q?: string; limit?: number }
 */
export type QueryParams<T extends OperationName> =
  T extends keyof OperationDataTypes
    ? 'query' extends keyof OperationDataTypes[T]
      ? OperationDataTypes[T] extends { query?: infer Q }
        ? [NonNullable<Q>] extends [never]
          ? never
          : NonNullable<Q>
        : never
      : never
    : never

/**
 * Extract response type for a specific HTTP status code.
 *
 * @example
 * type LoginSuccess = FormResponse<'api:login', 201>  // { access_token: string; ... }
 * type LoginError = FormResponse<'api:login', 400>    // { detail: string; ... }
 */
export type FormResponse<T extends OperationName, Status extends number> =
  T extends keyof OperationResponseTypes
    ? Status extends keyof OperationResponseTypes[T]
      ? OperationResponseTypes[T][Status]
      : never
    : never

/**
 * Extract successful response type (200 or 201).
 * Convenience helper for the most common case.
 *
 * @example
 * type Books = SuccessResponse<'api:books'>  // Book[]
 * type NewBook = SuccessResponse<'api:book_create'>  // Book
 */
export type SuccessResponse<T extends OperationName> =
  T extends keyof OperationResponseTypes
    ? OperationResponseTypes[T] extends { 200: infer R }
      ? R
      : OperationResponseTypes[T] extends { 201: infer R }
        ? R
        : OperationResponseTypes[T] extends { 204: infer R }
          ? R
          : never
    : never

/**
 * Extract error response type.
 * Returns the union of all error response types for an operation.
 *
 * @example
 * type LoginErrors = ErrorResponse<'api:login'>  // { detail: string; ... }
 */
export type ErrorResponse<T extends OperationName> = OperationErrorTypes[T]

/**
 * Extract all possible response types as a union.
 *
 * @example
 * type AllResponses = AnyResponse<'api:login'>  // success | error union
 */
export type AnyResponse<T extends OperationName> =
  T extends keyof OperationResponseTypes
    ? OperationResponseTypes[T][keyof OperationResponseTypes[T]]
    : never

// ============================================================================
// Utility Types for Forms
// ============================================================================

/**
 * Make all form input properties optional.
 * Useful for initializing form state with empty values.
 *
 * @example
 * const initialData: PartialFormInput<'api:login'> = {}
 */
export type PartialFormInput<T extends OperationName> = Partial<FormInput<T>>

/**
 * Inertia-style form state with validation errors.
 *
 * @example
 * const formState: FormState<'api:login'> = {
 *   data: { username: '', password: '' },
 *   errors: {},
 *   processing: false,
 *   wasSuccessful: false,
 *   recentlySuccessful: false,
 * }
 */
export interface FormState<T extends OperationName> {
  data: FormInput<T>
  errors: Partial<Record<keyof FormInput<T>, string | string[]>>
  processing: boolean
  wasSuccessful: boolean
  recentlySuccessful: boolean
}

/**
 * Check if an operation has a request body.
 */
export type HasBody<T extends OperationName> = [FormInput<T>] extends [never] ? false : true

/**
 * Check if an operation has path parameters.
 */
export type HasPathParams<T extends OperationName> = [PathParams<T>] extends [never] ? false : true

/**
 * Check if an operation has query parameters.
 */
export type HasQueryParams<T extends OperationName> = [QueryParams<T>] extends [never] ? false : true
`
}

/**
 * Generate schemas.ts from routes.json and hey-api types.gen.ts.
 *
 * @param routesJsonPath - Path to routes.json
 * @param outputDir - Output directory (contains api/types.gen.ts)
 * @returns true if file was changed, false if unchanged
 */
export async function emitSchemasTypes(routesJsonPath: string, outputDir: string, schemasOutputPath?: string, projectRoot = process.cwd()): Promise<boolean> {
  const outDir = path.resolve(projectRoot, outputDir)
  const outFile = schemasOutputPath ? path.resolve(projectRoot, schemasOutputPath) : path.join(outDir, "schemas.ts")
  const schemasDir = path.dirname(outFile)
  const apiTypesPath = path.join(outDir, "api", "types.gen.ts")
  const apiTypesImportPath = toImportPath(schemasDir, apiTypesPath)

  // Check if hey-api types exist
  if (!fs.existsSync(apiTypesPath)) {
    // eslint-disable-next-line no-console
    console.warn("litestar-vite: api/types.gen.ts not found, skipping schemas.ts generation")
    return false
  }

  // Check if routes.json exists
  if (!fs.existsSync(routesJsonPath)) {
    // eslint-disable-next-line no-console
    console.warn("litestar-vite: routes.json not found, skipping schemas.ts generation")
    return false
  }

  // Read and parse routes.json
  const routesContent = await fs.promises.readFile(routesJsonPath, "utf-8")
  const routesJson: RoutesJson = JSON.parse(routesContent)

  // Read and parse hey-api types
  const typesContent = await fs.promises.readFile(apiTypesPath, "utf-8")
  const parsedTypes = parseHeyApiTypes(typesContent)

  // Create operation mappings
  const mappings = createOperationMappings(routesJson.routes, parsedTypes)

  // Generate schemas.ts content
  const content = generateSchemasTs(mappings, apiTypesImportPath)

  // Write if changed
  await fs.promises.mkdir(schemasDir, { recursive: true })
  const result = await writeIfChanged(outFile, content, { encoding: "utf-8" })

  return result.changed
}
