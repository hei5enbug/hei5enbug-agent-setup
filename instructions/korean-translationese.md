# Korean Translationese Signals

For short Korean technical updates, keep the author's technical terms. Leave natural, accurate sentences
unchanged. When the verb is conversational shorthand, change only that verb to name the operation,
as in `프로그램을 실행했습니다`. Treat the examples below as contextual signals.

| ID | Signal | Context-aware treatment |
|---|---|---|
| A-1 | Repeated `~에 대해(서)` in one paragraph | Attach the object marker directly when natural. |
| A-2 | Repeated `~를 통해/통하여` | Use `~로`, `~해서`, or a direct verb according to meaning. |
| A-3 | `~에 있어(서)` | Prefer `~에서`, `~을 볼 때`, or a direct clause. |
| A-4 | Repeated `~라는 점에서` | State the reason or relation directly. |
| A-5 | `~와 관련하여/관련된` | Prefer `~에`, `~의`, or a concrete verb. |
| A-6 | Repeated `~에 기반하여/바탕으로` | Use `~로`, `~을 근거로`, or `~을 보고`. |
| A-7 | Literal have, make, take, or give construction, including physical verbs applied to data or abstract relations | Restore a Korean verb, adjective, or exact domain operation. |
| A-8 | Double passive such as `판단되어진다` | Use one passive or active voice: `판단된다`. |
| A-9 | Passive with `~에 의해` | Make the actor the subject when the actor is known. |
| A-10 | Repeated `~할 수 있다` | State directly only when possibility is not part of the claim. |
| A-11 | Repeated `~을 위해` | Use `~려고`, `~도록`, or a direct modifier when accurate. |
| A-15 | Abstract subject with a cognitive verb | Use a concrete subject or split evidence from the claim. |
| A-16 | Repeated `그/그녀/그것/그들` | Omit it or use a title or noun phrase where Korean permits. |
| A-18 | Long left-branching modifier | Split the sentence or place the explanation after the noun. |
| A-19 | `~에서의/~에로의/~으로의/~에의` | Expand it into a clause. Ignore ordinary `~의`. |

Useful local repairs include:

| Source | Possible rewrite |
|---|---|
| `X에 대해 논의한다` | `X를 논의한다` |
| `경쟁력을 가지고 있다` | `경쟁력이 있다` or `경쟁력이 강하다` |
| `AI에 의해 생성된` | `AI가 만든` |
| `합의가 이루어졌다` | `합의했다` or `합의에 이르렀다` |
| `좌표를 비운다` | `좌표를 빈값으로 둔다` when the contract means an empty value |
| `응답이 돌아간다` | `응답을 반환한다` |
| `시설이 달린다` | `시설이 속한다` when the sentence describes membership |

Use these as examples, not fixed substitutions.
