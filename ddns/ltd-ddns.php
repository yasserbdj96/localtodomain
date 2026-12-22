<?php
// LocalToDomain dynamic DNS endpoint. Upload to your website, for example https://yasserbdj96.com/ltd-ddns.php
// The server calls it with POST and the header X-LTD-Key. The visitor's IP is taken as the new home IP.
declare(strict_types=1);
header('Content-Type: application/json');
header('Cache-Control: no-store');

function out($code, $data) { http_response_code($code); echo json_encode($data); exit; }

$file = null;
foreach ([dirname(__DIR__) . '/ltd-ddns-config.php', __DIR__ . '/ltd-ddns-config.php'] as $f) {
    if (is_file($f)) { $file = $f; break; }
}
if (!$file) out(500, ['ok' => false, 'message' => 'Config file ltd-ddns-config.php is missing']);
$cfg = require $file;

if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') out(405, ['ok' => false, 'message' => 'POST only']);
$given = $_SERVER['HTTP_X_LTD_KEY'] ?? '';
if (strlen((string)$cfg['secret']) < 16 || !is_string($given) || !hash_equals((string)$cfg['secret'], $given)) {
    sleep(1);
    out(403, ['ok' => false, 'message' => 'Wrong key']);
}

$ip = $_SERVER['REMOTE_ADDR'] ?? '';
if (!empty($cfg['trust_header']) && !empty($_SERVER[$cfg['trust_header']])) {
    $ip = trim(explode(',', (string)$_SERVER[$cfg['trust_header']])[0]);
}
if (!filter_var($ip, FILTER_VALIDATE_IP, FILTER_FLAG_IPV4 | FILTER_FLAG_NO_PRIV_RANGE | FILTER_FLAG_NO_RES_RANGE)) {
    out(400, ['ok' => false, 'message' => 'Not a public IPv4 address: ' . $ip]);
}

// The IPv4 address this hosting server uses for outgoing requests.
function outgoing_ip() {
    $ch = curl_init('https://api.ipify.org');
    curl_setopt_array($ch, [CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 10, CURLOPT_IPRESOLVE => CURL_IPRESOLVE_V4]);
    $ip = curl_exec($ch);
    curl_close($ch);
    return is_string($ip) ? trim($ip) : '';
}

function api($method, $path, $key, $body = '') {
    $ch = curl_init('https://api.panel.octenium.com' . $path);
    curl_setopt_array($ch, [
        CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 20, CURLOPT_CUSTOMREQUEST => $method,
        CURLOPT_IPRESOLVE => CURL_IPRESOLVE_V4,
        CURLOPT_HTTPHEADER => ['x-api-key: ' . $key, 'Content-Type: application/x-www-form-urlencoded'],
    ]);
    if ($method === 'POST') curl_setopt($ch, CURLOPT_POSTFIELDS, $body);
    $raw = curl_exec($ch);
    $code = curl_getinfo($ch, CURLINFO_HTTP_CODE);
    curl_close($ch);
    $data = json_decode((string)$raw, true);
    if ($raw === false || !is_array($data) || ($data['api-status'] ?? '') !== 'success') {
        // Only reachable with the correct X-LTD-Key.
        global $file;
        out(502, ['ok' => false, 'message' => 'Octenium API error (HTTP ' . $code . ')',
                  'reply' => substr((string)$raw, 0, 500), 'outgoing_ip' => outgoing_ip(),
                  'config' => $file, 'api_key_length' => strlen($key)]);
    }
    return $data['api-response'] ?? [];
}

function field($r, $keys) {
    foreach ($keys as $k) if (isset($r[$k]) && is_scalar($r[$k])) return (string)$r[$k];
    return '';
}

$key = trim((string)$cfg['api_key']);
$domain = strtolower(rtrim((string)$cfg['domain'], '.'));
$order = (string)($cfg['order_id'] ?? '');
if ($order === '') {
    $r = api('GET', '/domains?domain-name=' . urlencode($domain), $key);
    $ids = array_keys($r['domains'] ?? []);
    $order = $ids ? (string)$ids[0] : '';
    if ((int)$order <= 0) out(502, ['ok' => false, 'message' => 'Could not find the order id. Set order_id in the config']);
}

$records = api('POST', '/domains/dns-records/list', $key, 'order-id=' . urlencode($order) . '&types[]=A')['records'] ?? [];
if (($_GET['action'] ?? '') === 'records') out(200, ['ok' => true, 'order' => $order, 'raw' => $records]);

$wanted = array_map('strval', $cfg['records'] ?? ['*']);
$changed = []; $same = []; $seen = [];
foreach ($records as $r) {
    if (!is_array($r)) continue;
    $name = strtolower(rtrim(field($r, ['name', 'host', 'record-name']), '.'));
    $suffix = '.' . $domain;
    if ($name === $domain || $name === '') $name = '@';
    elseif (substr($name, -strlen($suffix)) === $suffix) $name = substr($name, 0, -strlen($suffix));
    if (!in_array($name, $wanted, true)) continue;
    $seen[$name] = true;
    $value = field($r, ['value', 'data', 'content', 'record', 'address']);
    $line = field($r, ['line', 'id']);
    if ($value === $ip) { $same[] = $name; continue; }
    if ($line === '') out(500, ['ok' => false, 'message' => 'Unknown record format. Call with ?action=records to inspect it']);
    api('POST', '/domains/dns-records/update', $key,
        'order-id=' . urlencode($order) . '&line=' . urlencode($line) . '&type=A&ttl=' . (int)($cfg['ttl'] ?? 300) . '&value=' . urlencode($ip));
    $changed[] = $name;
}
$missing = array_values(array_diff($wanted, array_keys($seen)));
out(200, ['ok' => true, 'ip' => $ip, 'changed' => $changed, 'unchanged' => $same, 'missing' => $missing,
          'message' => $changed ? '' : ($missing && !$same ? 'No matching A record: ' . implode(', ', $missing) : 'IP unchanged')]);