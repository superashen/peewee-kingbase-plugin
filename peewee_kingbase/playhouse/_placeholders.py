"""Mode-aware SQL placeholder translation for asynckb."""

import re
_DOLLAR_QUOTE = re.compile(r"\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$")

def translate_placeholders(sql, params=None, kes_mode=None):
    """仅转换 SQL 代码区的 DB-API 占位符，保留字面量与注释。

    直接调用时可不传 params，用于查看转换结果；执行入口会传入实际
    参数并校验数量，避免把原生 SQL 中的非绑定文本误当作参数。
    注释语法按目标模式识别：MySQL 模式中的 # 可紧邻代码；
    #>、#>>、#- 则是可执行运算符，不开启行注释。
    """
    output = []
    index = count = 0
    native_placeholders = False
    length = len(sql)
    paired = {'[': ']', '{': '}', '(': ')', '<': '>'}
    while index < length:
        char = sql[index]

        # Oracle q'[...]' 字面量也可能包含 %s。
        if (char in 'qQ' and index + 2 < length and
                sql[index + 1] == "'" and
                (index == 0 or not (sql[index - 1].isalnum() or
                                    sql[index - 1] == '_'))):
            delimiter = sql[index + 2]
            closing = paired.get(delimiter, delimiter) + "'"
            end = sql.find(closing, index + 3)
            if end < 0:
                raise ValueError('Unterminated Oracle quoted SQL literal.')
            end += len(closing)
            output.append(sql[index:end])
            index = end
            continue

        if char in ("'", '"', '`'):
            start = index
            quote = char
            # Standard SQL strings use doubled quotes. Backslash escaping is
            # explicit in E'...' and in MySQL-compatible string syntax.
            escaped = quote == "'" and (
                kes_mode == 'mysql' or
                (start > 0 and sql[start - 1] in 'eE' and
                 (start == 1 or not (sql[start - 2].isalnum() or
                                     sql[start - 2] == '_'))))
            index += 1
            while index < length:
                if escaped and sql[index] == '\\':
                    index += 2
                elif sql[index] == quote:
                    if index + 1 < length and sql[index + 1] == quote:
                        index += 2
                    else:
                        index += 1
                        break
                else:
                    index += 1
            else:
                raise ValueError('Unterminated SQL quoted value or identifier.')
            output.append(sql[start:index])
            continue

        if (sql.startswith('--', index) or
                (kes_mode == 'mysql' and char == '#' and
                 not sql.startswith(('#>', '#-'), index))):
            end = sql.find('\n', index)
            if end < 0:
                output.append(sql[index:])
                break
            output.append(sql[index:end + 1])
            index = end + 1
            continue

        if sql.startswith('/*', index):
            start = index
            index += 2
            depth = 1
            while index < length and depth:
                if sql.startswith('/*', index):
                    depth += 1
                    index += 2
                elif sql.startswith('*/', index):
                    depth -= 1
                    index += 2
                else:
                    index += 1
            if depth:
                raise ValueError('Unterminated SQL block comment.')
            output.append(sql[start:index])
            continue

        if char == '$':
            match = _DOLLAR_QUOTE.match(sql, index)
            if match:
                delimiter = match.group()
                end = sql.find(delimiter, match.end())
                if end < 0:
                    raise ValueError('Unterminated dollar-quoted SQL literal.')
                end += len(delimiter)
                output.append(sql[index:end])
                index = end
                continue
            if index + 1 < length and sql[index + 1].isdigit():
                end = index + 2
                while end < length and sql[end].isdigit():
                    end += 1
                native_placeholders = True
                output.append(sql[index:end])
                index = end
                continue

        if sql.startswith('%%', index):
            output.append('%')
            index += 2
        elif sql.startswith('%s', index):
            count += 1
            output.append('$%d' % count)
            index += 2
        else:
            output.append(char)
            index += 1

    if count and native_placeholders:
        raise ValueError('Mixed SQL placeholder styles are not supported.')
    if params is not None and not native_placeholders and count != len(params):
        raise ValueError('SQL placeholder count does not match bound parameters.')
    return ''.join(output)
