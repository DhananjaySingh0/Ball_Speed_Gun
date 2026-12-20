<?php
/* App Videos inside the staff panel: every video the app sent, with the speed the analyser read.
 * The list and the video files come from the speed analyser (speed_url of wpl2-secrets/app.php) through this page, so the browser only talks to the website.
 * A speed typed here is saved the way staff/player.php saves it: trial_balls and the report card, so the ranking follows.
 *   app_videos.php            the staff page (staff menu on top, the list below it)
 *   app_videos.php?a=page     the list itself, shown inside the staff page
 *   app_videos.php?a=data     the list (JSON)
 *   app_videos.php?a=file     a video of the analyser (signed link made by the analyser)
 *   app_videos.php?a=save     POST JSON {player_id, ball, speed_kmh}, header X-CSRF */
require_once __DIR__ . '/../includes/staff.php';
require_once __DIR__ . '/../includes/appball.php';
$s = require_staff();
$cfg = app_config();
$analyserUrl = rtrim((string)($cfg['speed_url'] ?? ''), '/');
$a = (string)($_GET['a'] ?? '');

function av_json(array $d, int $code = 200): never {
    http_response_code($code);
    header('Content-Type: application/json; charset=utf-8'); header('Cache-Control: no-store');
    echo json_encode($d, JSON_UNESCAPED_UNICODE); exit;
}

/** Tells the analyser a speed was typed by hand, so its output video, JSON and Excel show it (the same as typing it on the analyser's own page).
 *  save_site=false: this site has already saved the speed, the analyser must not log in here again. Returns [ok, message]. */
function av_push_manual(string $analyserUrl, array $cfg, string $key, float $speed): array {
    if ($analyserUrl === '' || !preg_match('/^[a-f0-9]{32}$/', $key)) return [false, 'no analyser video for this ball'];
    $h = curl_init($analyserUrl . '/api/app/admin/manual-speed');
    curl_setopt_array($h, [CURLOPT_POST => true, CURLOPT_POSTFIELDS => json_encode(['key' => $key, 'speed_kmh' => $speed, 'save_site' => false]), CURLOPT_RETURNTRANSFER => true,
        CURLOPT_HTTPHEADER => ['Content-Type: application/json', 'X-API-Key: ' . ($cfg['speed_key'] ?? '')], CURLOPT_CONNECTTIMEOUT => 5, CURLOPT_TIMEOUT => 180]);
    $body = curl_exec($h); $st = (int)curl_getinfo($h, CURLINFO_HTTP_CODE);
    $r = is_string($body) ? json_decode($body, true) : null;
    if ($st === 200 && is_array($r) && !empty($r['success'])) return [true, ''];
    $msg = (is_array($r) && !empty($r['message'])) ? (string)$r['message'] : 'analyser answered ' . $st;
    error_log('app_videos: analyser manual-speed failed for ' . $key . ': ' . $msg);
    return [false, $msg];
}

if ($a === '') {                                  // inside the staff layout: the staff menu on top, the list in a frame below it
    staff_head('App Videos', $s, 'speeds.php');
    ?><iframe id="avframe" src="app_videos.php?a=page" title="App Videos" style="display:block;width:100%;min-height:85vh;border:0"></iframe>
<script>
(function () {
  var f = document.getElementById('avframe');
  function fit() { try { f.style.height = Math.max(600, f.contentDocument.documentElement.scrollHeight) + 'px'; } catch (e) {} }
  f.addEventListener('load', function () { fit(); setInterval(fit, 500); });
})();
</script>
<?php staff_foot(); exit;
}

if ($a === 'data') {
    session_write_close();
    if ($analyserUrl === '') av_json(['success' => false, 'message' => 'The speed analyser address (speed_url) is not set on this server.'], 503);
    [$st, $body] = analyser($cfg, '/api/app/admin/videos');
    $d = json_decode($body, true);
    if ($st !== 200 || !is_array($d) || empty($d['success'])) av_json(['success' => false, 'message' => 'The speed analyser could not be reached. Try again in a moment.'], 502);

    /* Test videos the analyser still holds (it has no delete): their ids are in storage/analyser_hidden_ids.txt, one per line, and are not shown here. */
    $hid = []; $hf = dirname(__DIR__) . '/storage/analyser_hidden_ids.txt';
    if (is_file($hf)) foreach ((array)file($hf, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES) as $hl) { $hl = trim($hl); if (preg_match('/^[0-9a-f]{32}$/', $hl)) $hid[$hl] = true; }
    if ($hid) {
        foreach ($d['players'] as &$hp) $hp['videos'] = array_values(array_filter($hp['videos'] ?? [], fn($v) => !isset($hid[(string)($v['key'] ?? '')])));
        unset($hp);
        $d['players'] = array_values(array_filter($d['players'], fn($p) => !empty($p['videos'])));
        $d['legacy'] = array_values(array_filter($d['legacy'] ?? [], fn($v) => !isset($hid[(string)($v['key'] ?? '')])));
    }

    $city = staff_city($s);                       // city staff see their own city only
    if ($city !== null) {
        $mine = db()->prepare('SELECT id FROM players WHERE city_id=?'); $mine->execute([$city]);
        $ok = array_flip(array_map('strval', $mine->fetchAll(PDO::FETCH_COLUMN)));
        $d['players'] = array_values(array_filter($d['players'] ?? [], fn($p) => isset($ok[(string)$p['player_id']])));
        $d['legacy'] = [];
    }
    $manual = [];                                 // a speed typed by staff wins over the analyser's: show the saved one
    foreach (jobs_db()->query('SELECT request_id, player_id, ball_no FROM sq2_app_ball_jobs WHERE manual=1 AND request_id IS NOT NULL') as $r) $manual[$r['request_id']] = $r['player_id'] . '-' . $r['ball_no'];
    $saved = [];
    foreach (db()->query('SELECT player_id, ball_no, speed_kmph FROM trial_balls') as $r) $saved[$r['player_id'] . '-' . $r['ball_no']] = (float)$r['speed_kmph'];
    $link = function (array &$v) {
        foreach (['input_url', 'output_url'] as $k)
            if (!empty($v[$k]) && str_starts_with($v[$k], '/api/app/admin/file?')) $v[$k] = 'app_videos.php?a=file&' . substr($v[$k], strlen('/api/app/admin/file?'));
    };
    /* The analyser numbers every upload 1, 2, 3, 4 ...; the website knows the real ball (B1-B3) and which take it is. A retake of B1 is "B1 (retake)": the newest take with a speed (read or typed) is the one that counts, the other bad takes are "old". */
    $takeOf = []; $perBall = [];
    foreach (jobs_db()->query('SELECT id, player_id, ball_no, request_id, status, manual FROM sq2_app_ball_jobs ORDER BY id') as $r) $perBall[$r['player_id'] . '-' . $r['ball_no']][] = $r;
    foreach ($perBall as $list) {
        $countedId = null; foreach (array_reverse($list) as $r) if ($r['status'] === 'measured' || (int)$r['manual'] === 1) { $countedId = $r['id']; break; }
        $lastId = end($list)['id']; $n = count($list);
        foreach ($list as $i => $r) if ($r['request_id']) $takeOf[$r['request_id']] = ['ball' => (int)$r['ball_no'], 'take' => $i + 1, 'takes' => $n, 'counted' => $countedId === $r['id'], 'old' => $n > 1 && $countedId !== $r['id'] && $lastId !== $r['id']];
    }
    $catOf = [];   // age category (U15 / U19 / U23) of each player, for the Category column
    $pids = array_values(array_unique(array_map('intval', array_column($d['players'], 'player_id'))));
    if ($pids) {
        $cq = db()->prepare('SELECT id, age_category FROM players WHERE id IN (' . implode(',', array_fill(0, count($pids), '?')) . ')');
        $cq->execute($pids);
        foreach ($cq->fetchAll() as $cr) $catOf[(int)$cr['id']] = (string)$cr['age_category'];
    }
    foreach ($d['players'] as &$p) {
        $p['category'] = ($catOf[(int)($p['player_id'] ?? 0)] ?? '') ?: (string)($p['category'] ?? '');   // the trial site's value, else the analyser's
        foreach ($p['videos'] as &$v) {
        if (isset($takeOf[$v['key'] ?? ''])) foreach ($takeOf[$v['key']] as $tk => $tv) $v[$tk] = $tv;
        $key = $manual[$v['key'] ?? ''] ?? null;
        if ($key !== null && isset($saved[$key])) { $v['speed_kmh'] = $saved[$key]; $v['speed_type'] = 'MANUAL'; $v['placeholder'] = false; $v['message'] = null; }
        $link($v);
        }
        unset($v);
    }
    unset($p);
    foreach ($d['legacy'] as &$v) $link($v);
    unset($v);
    av_json($d);
}

if ($a === 'file') {                              // the analyser signs the link; this only passes it on, with Range so videos can be skipped through
    session_write_close();
    $q = http_build_query(array_intersect_key($_GET, array_flip(['key', 'kind', 'exp', 'sig'])));
    if ($analyserUrl === '' || $q === '') { http_response_code(404); exit; }
    while (ob_get_level()) ob_end_clean();
    $h = curl_init($analyserUrl . '/api/app/admin/file?' . $q);
    curl_setopt_array($h, [
        CURLOPT_HTTPHEADER => !empty($_SERVER['HTTP_RANGE']) ? ['Range: ' . $_SERVER['HTTP_RANGE']] : [],
        CURLOPT_CONNECTTIMEOUT => 5, CURLOPT_TIMEOUT => 0,
        CURLOPT_HEADERFUNCTION => function ($c, $line) {
            $t = trim($line);
            if (stripos($t, 'HTTP/') === 0) { if (preg_match('#\s(\d{3})\b#', $t, $m)) http_response_code((int)$m[1]); }
            else foreach (['content-type', 'content-length', 'content-range', 'accept-ranges', 'content-disposition'] as $n) if (stripos($t, $n . ':') === 0) header($t);
            return strlen($line);
        },
        CURLOPT_WRITEFUNCTION => function ($c, $chunk) { echo $chunk; flush(); return strlen($chunk); },
    ]);
    curl_exec($h);
    exit;
}

/* Admin tool: the old takes (a ball sent again; only the newest take with a speed counts) are hidden on the pages. ?a=purge_old lists them and, after a tick
 * and a click, deletes them from the analyser for good (input and output video, Excel, JSON). Same rule that marks a take "old" in ?a=data. */
function av_old_takes(array $cfg): array {
    [$st, $body] = analyser($cfg, '/api/app/admin/videos');
    $d = json_decode($body, true);
    if ($st !== 200 || !is_array($d) || !isset($d['players'])) return [null, []];
    $info = [];
    foreach ($d['players'] as $p) foreach ($p['videos'] ?? [] as $v) $info[(string)($v['key'] ?? '')] = ['player_id' => $p['player_id'] ?? '', 'name' => $p['name'] ?? '', 'uploaded_at' => $v['uploaded_at'] ?? '', 'status' => $v['status'] ?? ''];
    $per = [];
    foreach (jobs_db()->query('SELECT id, player_id, ball_no, request_id, status, manual FROM sq2_app_ball_jobs ORDER BY id') as $r) $per[$r['player_id'] . '-' . $r['ball_no']][] = $r;
    $old = [];
    foreach ($per as $list) {
        $n = count($list); if ($n < 2) continue;
        $countedId = null; foreach (array_reverse($list) as $r) if ($r['status'] === 'measured' || (int)$r['manual'] === 1) { $countedId = $r['id']; break; }
        $lastId = end($list)['id'];
        foreach ($list as $i => $r) {
            if ($r['id'] === $countedId || $r['id'] === $lastId || empty($r['request_id'])) continue;
            $k = (string)$r['request_id'];
            if (!isset($info[$k]) || in_array($info[$k]['status'], ['PENDING', 'QUEUED', 'PROCESSING'], true)) continue;   // gone already, or still being analysed
            $old[] = ['key' => $k, 'ball' => (int)$r['ball_no'], 'take' => $i + 1, 'takes' => $n] + $info[$k];
        }
    }
    return [$d, $old];
}
if ($a === 'purge_old' || $a === 'purge_old_step') {
    if (($s['role'] ?? '') !== 'admin') av_json(['success' => false, 'message' => 'Only an admin can do this.'], 403);
    if ($a === 'purge_old_step') {
        if ($_SERVER['REQUEST_METHOD'] !== 'POST' || !hash_equals(csrf_token(), (string)($_SERVER['HTTP_X_CSRF'] ?? ''))) av_json(['success' => false, 'message' => 'Reload the page and try again.'], 403);
        session_write_close();
        [$d, $old] = av_old_takes($cfg);
        if ($d === null) av_json(['success' => false, 'message' => 'The speed analyser could not be reached.'], 502);
        $skip = array_filter(explode(',', (string)($_GET['skip'] ?? '')), fn($x) => preg_match('/^[a-f0-9]{32}$/', $x));
        $done = 0; $failed = [];
        foreach ($old as $o) {
            if (in_array($o['key'], $skip, true)) continue;
            if ($done + count($failed) >= 5) break;
            $h = curl_init($analyserUrl . '/api/app/admin/delete');
            curl_setopt_array($h, [CURLOPT_POST => true, CURLOPT_POSTFIELDS => json_encode(['key' => $o['key']]), CURLOPT_RETURNTRANSFER => true,
                CURLOPT_HTTPHEADER => ['Content-Type: application/json', 'X-API-Key: ' . ($cfg['speed_key'] ?? '')], CURLOPT_CONNECTTIMEOUT => 5, CURLOPT_TIMEOUT => 60]);
            $body = curl_exec($h); $r = is_string($body) ? json_decode($body, true) : null;
            if ((int)curl_getinfo($h, CURLINFO_HTTP_CODE) === 200 && is_array($r) && !empty($r['success'])) { $done++; error_log('app_videos: deleted old take ' . $o['key'] . ' (player ' . $o['player_id'] . ' ball ' . $o['ball'] . ') by staff ' . ($s['username'] ?? '')); }
            else $failed[] = $o['key'];
        }
        av_json(['success' => true, 'done' => $done, 'failed' => $failed, 'left' => max(0, count($old) - $done - count($failed) - count($skip))]);
    }
    [$d, $old] = av_old_takes($cfg);
    staff_head('Delete old takes', $s, 'speeds.php');
    if ($d === null) { echo '<section class="card"><p>The speed analyser could not be reached.</p></section>'; staff_foot(); exit; }
    ?><section class="card"><h1>Delete old takes from the analyser</h1>
<p>When a ball was sent again, only the newest take with a speed counts; the earlier takes are hidden on the App Videos pages. These are those earlier takes. Deleting removes their input video, output video, Excel and JSON from the server <b>for good</b>. The counted take of each ball is never touched.</p>
<?php if (!$old): ?><p class="muted">There are no old takes to delete.</p>
<?php else: ?>
<div style="overflow-x:auto"><table class="tbl"><tr><th>Player</th><th>Ball</th><th>Take</th><th>Sent</th></tr>
<?php foreach ($old as $o): ?><tr><td><b><?= e($o['name']) ?></b> <small class="muted"><?= e((string)$o['player_id']) ?></small></td><td>B<?= (int)$o['ball'] ?></td><td><?= (int)$o['take'] ?> of <?= (int)$o['takes'] ?></td><td><?= e($o['uploaded_at'] ? date('j M, g:i a', strtotime($o['uploaded_at'])) : '') ?></td></tr>
<?php endforeach; ?></table></div>
<p><label><input type="checkbox" id="ok"> I have checked the list. Delete these <?= count($old) ?> videos for good.</label></p>
<button class="btn" id="go" type="button" disabled>Delete <?= count($old) ?> old takes</button> <p id="out" class="muted"></p>
<script>
(function () {
  var ok = document.getElementById('ok'), btn = document.getElementById('go'), out = document.getElementById('out'), total = 0, bad = [];
  ok.onchange = function () { btn.disabled = !ok.checked; };
  function step() {
    fetch('app_videos.php?a=purge_old_step&skip=' + bad.join(','), { method: 'POST', headers: { 'X-CSRF': <?= json_encode(csrf_token()) ?> } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.success) { out.textContent = d.message || 'Stopped.'; btn.disabled = false; return; }
        total += d.done; d.failed.forEach(function (k) { bad.push(k); });
        out.textContent = 'Deleted: ' + total + ' - failed: ' + bad.length + ' - left: ' + d.left;
        if (d.left > 0 && (d.done > 0 || d.failed.length > 0)) step(); else out.textContent += ' - finished.';
      }).catch(function () { out.textContent = 'Stopped (network). Reload this page to see what is left.'; });
  }
  btn.onclick = function () { btn.disabled = true; ok.disabled = true; out.textContent = 'Deleting...'; step(); };
})();
</script>
<?php endif; ?></section>
<?php staff_foot(); exit;
}

/* Admin tool: speeds typed by hand before the analyser was told about them. ?a=resync is the page, ?a=resync_step does a few balls at a time. */
function av_unsynced(array $cfg): array {
    [$st, $body] = analyser($cfg, '/api/app/admin/videos');
    $d = json_decode($body, true);
    if ($st !== 200 || !is_array($d) || empty($d['players'])) return [null, []];
    $manual = [];
    foreach (jobs_db()->query('SELECT request_id, player_id, ball_no FROM sq2_app_ball_jobs WHERE manual=1 AND request_id IS NOT NULL') as $r) $manual[$r['request_id']] = $r['player_id'] . '-' . $r['ball_no'];
    $saved = [];
    foreach (db()->query('SELECT player_id, ball_no, speed_kmph FROM trial_balls') as $r) $saved[$r['player_id'] . '-' . $r['ball_no']] = (float)$r['speed_kmph'];
    $todo = [];
    foreach ($d['players'] as $p) foreach ($p['videos'] ?? [] as $v) {
        $k = (string)($v['key'] ?? ''); $pb = $manual[$k] ?? null;
        if ($pb === null || !isset($saved[$pb]) || $saved[$pb] <= 0) continue;
        $has = isset($v['speed_kmh']) && is_numeric($v['speed_kmh']);
        if (($v['speed_type'] ?? '') === 'MANUAL' && $has && abs((float)$v['speed_kmh'] - $saved[$pb]) < 0.05) continue;   // already the same on the analyser
        if (in_array($v['status'] ?? '', ['PENDING', 'QUEUED', 'PROCESSING', 'FAILED'], true)) continue;
        $todo[] = [$k, $saved[$pb]];
    }
    return [$d, $todo];
}
if ($a === 'resync' || $a === 'resync_step') {
    if (($s['role'] ?? '') !== 'admin') av_json(['success' => false, 'message' => 'Only an admin can do this.'], 403);
    if ($a === 'resync_step') {
        if ($_SERVER['REQUEST_METHOD'] !== 'POST' || !hash_equals(csrf_token(), (string)($_SERVER['HTTP_X_CSRF'] ?? ''))) av_json(['success' => false, 'message' => 'Reload the page and try again.'], 403);
        session_write_close();
        set_time_limit(0);
        [$d, $todo] = av_unsynced($cfg);
        if ($d === null) av_json(['success' => false, 'message' => 'The speed analyser could not be reached.'], 502);
        $done = 0; $failed = []; $skip = array_filter(explode(',', (string)($_GET['skip'] ?? '')), fn($x) => preg_match('/^[a-f0-9]{32}$/', $x));
        foreach ($todo as [$k, $speed]) {
            if (in_array($k, $skip, true)) continue;
            if ($done + count($failed) >= 2) break;
            [$ok, $note] = av_push_manual($analyserUrl, $cfg, $k, $speed);
            if ($ok) $done++; else $failed[] = ['key' => $k, 'message' => $note];
        }
        av_json(['success' => true, 'done' => $done, 'failed' => $failed, 'left' => max(0, count($todo) - $done - count($failed) - count($skip))]);
    }
    staff_head('Sync typed speeds', $s, 'speeds.php');
    ?><section class="card"><h1>Sync typed speeds to the analyser</h1>
<p>Speeds typed by hand here are saved on this site. This sends each one to the analyser too, so the output video, JSON and Excel show it. A few balls at a time; keep this page open.</p>
<button class="btn" id="go" type="button">Start</button> <p id="out" class="muted"></p></section>
<script>
(function () {
  var out = document.getElementById('out'), btn = document.getElementById('go'), total = 0, bad = [];
  function step() {
    fetch('app_videos.php?a=resync_step&skip=' + bad.join(','), { method: 'POST', headers: { 'X-CSRF': <?= json_encode(csrf_token()) ?> } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.success) { out.textContent = d.message || 'Stopped.'; btn.disabled = false; return; }
        total += d.done; d.failed.forEach(function (f) { bad.push(f.key); });
        out.textContent = 'Done: ' + total + ' - failed: ' + bad.length + ' - left: ' + d.left;
        if (d.left > 0 && (d.done > 0 || d.failed.length > 0)) step(); else { out.textContent += ' - finished.'; btn.disabled = false; }
      }).catch(function () { out.textContent = 'Stopped (network). Press Start to continue.'; btn.disabled = false; });
  }
  btn.onclick = function () { btn.disabled = true; out.textContent = 'Working...'; step(); };
})();
</script>
<?php staff_foot(); exit;
}

if ($a === 'delete') {                            // removes one video from the analyser (input and output video, Excel, JSON); admins only
    if ($_SERVER['REQUEST_METHOD'] !== 'POST') av_json(['success' => false, 'message' => 'Use POST.'], 405);
    if (($s['role'] ?? '') !== 'admin') av_json(['success' => false, 'message' => 'Only an admin can delete a video.'], 403);
    if (!hash_equals(csrf_token(), (string)($_SERVER['HTTP_X_CSRF'] ?? ''))) av_json(['success' => false, 'message' => 'Your session expired. Reload the page and try again.'], 403);
    $key = (string)((json_decode((string)file_get_contents('php://input'), true) ?: [])['key'] ?? '');
    if ($analyserUrl === '' || !preg_match('/^[a-f0-9]{32}$/', $key)) av_json(['success' => false, 'message' => 'Video not found.'], 404);
    $h = curl_init($analyserUrl . '/api/app/admin/delete');
    curl_setopt_array($h, [CURLOPT_POST => true, CURLOPT_POSTFIELDS => json_encode(['key' => $key]), CURLOPT_RETURNTRANSFER => true,
        CURLOPT_HTTPHEADER => ['Content-Type: application/json', 'X-API-Key: ' . ($cfg['speed_key'] ?? '')], CURLOPT_CONNECTTIMEOUT => 5, CURLOPT_TIMEOUT => 60]);
    $body = curl_exec($h); $st = (int)curl_getinfo($h, CURLINFO_HTTP_CODE);
    $r = is_string($body) ? json_decode($body, true) : null;
    if ($st !== 200 || !is_array($r) || empty($r['success'])) av_json(['success' => false, 'message' => (is_array($r) && !empty($r['message'])) ? (string)$r['message'] : 'The video could not be deleted. Try again in a moment.'], $st >= 400 ? $st : 502);
    av_json(['success' => true, 'key' => $key]);
}

if ($a === 'save') {
    if ($_SERVER['REQUEST_METHOD'] !== 'POST') av_json(['success' => false, 'message' => 'Use POST.'], 405);
    if (!hash_equals(csrf_token(), (string)($_SERVER['HTTP_X_CSRF'] ?? ''))) av_json(['success' => false, 'message' => 'Your session expired. Reload the page and try again.'], 403);
    $in = json_decode((string)file_get_contents('php://input'), true) ?: [];
    $pid = (int)($in['player_id'] ?? 0); $n = (int)($in['ball'] ?? 0);
    $speedIn = str_replace(',', '.', trim((string)($in['speed_kmh'] ?? '')));
    if (!staff_player($s, $pid)) av_json(['success' => false, 'message' => 'Player not found, or not in your city.'], 404);
    if ($n < 1 || $n > 3) av_json(['success' => false, 'message' => 'The ball must be B1, B2 or B3.'], 400);
    if (!is_numeric($speedIn) || (float)$speedIn < BALL_SPEED_MIN || (float)$speedIn > BALL_SPEED_MAX)
        av_json(['success' => false, 'message' => 'The speed must be between ' . BALL_SPEED_MIN . ' and ' . BALL_SPEED_MAX . ' km/h.'], 400);
    $speed = round((float)$speedIn, 1);
    $job = job_for($pid, $n);
    $old = player_balls($pid)[$n] ?? null;
    $video = $old['video'] ?? null;
    if (!empty($job['video']) && (!$video || !$job['manual'])) $video = $job['video'];      // the app's video goes with the speed, as on the player page
    if (!save_speed($pid, $n, $speed, $video)) av_json(['success' => false, 'message' => "There is no trial for this player's city, so the ball cannot be recorded."], 409);
    if ($job) { jobs_db()->prepare('UPDATE sq2_app_ball_jobs SET manual=1, updated_at=NOW() WHERE id=?')->execute([$job['id']]); copy_job((int)$job['id']); }
    $synced = null; $syncNote = '';
    if ($job && !empty($job['request_id'])) [$synced, $syncNote] = av_push_manual($analyserUrl, $cfg, (string)$job['request_id'], $speed);   // output video, JSON and Excel get the typed speed
    av_json(['success' => true, 'player_id' => $pid, 'ball' => $n, 'speed_kmh' => $speed, 'analyser_updated' => $synced, 'analyser_note' => $syncNote]);
}

/* The list itself is the analyser's own page (Ball_Speed_Gun: frontend/static/app-videos.html), so a change pushed to GitHub and deployed there shows
 * here too. It is fetched from the analyser (kept 60 seconds), the staff settings are put in front of it, and its own header is hidden. If the analyser
 * cannot be reached, or still has an older page without these settings, the copy below this block is shown instead. */
if ($a === 'page' && $analyserUrl !== '') {
    $cache = sys_get_temp_dir() . '/wpl_app_videos_page_' . md5($analyserUrl) . '.html';
    $remote = (is_file($cache) && filemtime($cache) > time() - 60) ? (string)file_get_contents($cache) : '';
    if ($remote === '') {
        $h = curl_init($analyserUrl . '/static/app-videos.html');
        curl_setopt_array($h, [CURLOPT_RETURNTRANSFER => true, CURLOPT_CONNECTTIMEOUT => 3, CURLOPT_TIMEOUT => 6, CURLOPT_FOLLOWLOCATION => false]);
        $body = curl_exec($h);
        if ($body !== false && (int)curl_getinfo($h, CURLINFO_HTTP_CODE) === 200 && is_string($body)) { $remote = $body; @file_put_contents($cache, $body, LOCK_EX); }
    }
    $plainTag = '<script src="/static/plain-language.js"></script>';
    if ($remote !== '' && strpos($remote, 'window.APP_VIDEOS') !== false && strpos($remote, $plainTag) !== false && strpos($remote, '</head>') !== false) {
        $canDelete = ($s['role'] ?? '') === 'admin';
        $conf = '<script>window.APP_VIDEOS = { noDelete: ' . ($canDelete ? 'false' : 'true') . ', dataUrl: ' . json_encode('app_videos.php?a=data') . ', saveSpeed: function (v, speed) {'
              . ' return fetch(' . json_encode('app_videos.php?a=save') . ', { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF": ' . json_encode(csrf_token()) . ' },'
              . ' body: JSON.stringify({ player_id: v.player_id, ball: v.ball, speed_kmh: speed }) }); },'
              . ' deleteVideo: function (v) { return fetch(' . json_encode('app_videos.php?a=delete') . ', { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF": ' . json_encode(csrf_token()) . ' },'
              . ' body: JSON.stringify({ key: v.key }) }); } };</script>';
        $remote = str_replace($plainTag, $conf . '<script src="../assets/js/app-plain-language.js"></script>', $remote);
        $remote = str_replace('</head>', '<style>header { display:none !important; }</style></head>', $remote);
        header('Content-Type: text/html; charset=utf-8');
        header('Cache-Control: no-store');
        echo $remote;
        exit;
    }
}
?>
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>App Videos</title>
<style>
  @import url('https://fonts.googleapis.com/css2?family=Exo+2:wght@400;600;700;800&display=swap');
  :root { color-scheme:light; --bg:#fbf9fb; --card:#ffffff; --card2:#fff0f8; --line:#eee0ec; --text:#1c1630; --muted:#6a6678; --pink:#c40075; --accent:#c40075; --red:#b3261e; --green:#127a4a; }
  * { box-sizing:border-box; }
  [hidden] { display:none !important; }
  body { margin:0; background:var(--bg); color:var(--text); font:14px/1.5 'Exo 2', system-ui, -apple-system, sans-serif; }
  header { background:var(--pink); color:#fff; }
  header a { color:#fff; min-height:44px; display:inline-flex; align-items:center; }
  header h1 { display:flex; align-items:center; gap:12px; }
  header img { width:72px; height:72px; margin:-10px 0; }
  .wrap { max-width:none; width:100%; margin:0; padding:0 24px; }
  header .wrap { display:flex; align-items:center; justify-content:space-between; gap:12px; padding-top:14px; padding-bottom:14px; flex-wrap:wrap; }
  h1 { font-size:20px; margin:0; }
  a { color:var(--accent); text-decoration:none; font-weight:600; }
  input, button { font:inherit; border-radius:8px; border:1px solid var(--line); padding:10px 14px; background:var(--card); color:var(--text); }
  button { cursor:pointer; background:var(--pink); color:#fff; font-weight:600; border-color:var(--pink); min-height:44px; }
  main.wrap { padding-top:20px; padding-bottom:60px; }
  .login { max-width:360px; margin:50px auto; background:var(--card); border:1px solid var(--line); border-radius:14px; padding:24px; display:flex; flex-direction:column; gap:12px; }
  .login input { background:var(--card2); }
  .stats { display:grid; grid-template-columns:repeat(3, minmax(0,1fr)); gap:18px; margin-bottom:22px; align-items:stretch; }
  .top-player .venue { display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
  .stat { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; }
  .stat b { display:block; font-size:26px; } .stat span { color:var(--muted); font-size:12px; }
  .tools { display:flex; gap:8px; margin-bottom:18px; } .tools input { flex:1; min-width:0; }
  .datebar { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin:-6px 0 18px; }
  .datebar .chip { background:var(--card); border:1px solid var(--pink); color:var(--pink); border-radius:20px; padding:5px 14px; font-size:13px; font-weight:700; }
  .datebar .chip[aria-pressed="true"] { background:var(--pink); color:#fff; }
  .datebar input[type=date] { padding:5px 10px; border-radius:20px; border-color:var(--pink); color:var(--pink); font-size:13px; font-weight:700; }
  .datebar .shown { flex-basis:100%; font-size:13px; color:var(--muted); }
  .note { margin-bottom:12px; color:var(--muted); } .note.error { color:var(--red); text-align:center; }
  .player { background:var(--card); border:1px solid var(--line); border-radius:14px; margin-bottom:14px; overflow:hidden; }
  .head { width:100%; display:flex; align-items:center; gap:12px; text-align:left; background:none; border:0; color:var(--text); padding:14px 16px; font-weight:400; }
  .avatar { width:42px; height:42px; flex:none; border-radius:50%; background:var(--pink); color:#fff; display:grid; place-items:center; font-weight:800; font-size:17px; }
  .who { flex:1; min-width:0; } .who b { display:block; font-size:16px; } .who span { color:var(--muted); font-size:12px; }
  .tally { display:flex; flex-wrap:wrap; gap:6px; justify-content:flex-end; }
  .tally .count b { margin-left:4px; }
  .count.ok { color:var(--green); border:2px solid var(--green); }
  .count.bad { color:#fff; background:#c0392b; border:2px solid #c0392b; font-weight:800; font-size:13px; padding:3px 12px; }
  .count.bad b { font-weight:900; }
  .count.bad { white-space:normal; max-width:100%; overflow-wrap:anywhere; border-radius:16px; }   /* a long "Speed not read" ball list wraps */
  .count { background:var(--card2); border:1px solid var(--line); border-radius:20px; padding:3px 12px; font-size:13px; font-weight:800; white-space:nowrap; }
  .count b { font-weight:900; }
  .folder.zone > .head { background:var(--card2); }
  .avatar.zone { border-radius:10px; }
  .avatar.city { border-radius:10px; background:var(--accent); }
  .inside { padding:0 12px 4px; }
  .inside .player { margin-bottom:10px; }
  .zones { display:grid; grid-template-columns:repeat(auto-fill, minmax(150px,1fr)); gap:12px; margin-bottom:18px; }
  .zone-tile { background:var(--card); border:2px solid var(--pink); border-radius:18px; padding:12px 8px; text-align:center; color:var(--pink); display:block; width:100%; }
  .zone-tile b { display:block; font-size:15px; font-weight:800; }
  .zone-tile strong { display:block; font-size:34px; line-height:1.15; font-weight:800; }
  .zone-tile span { display:block; font-size:12px; font-weight:700; }
  .zone-tile span.failed { margin-top:2px; color:#c0392b; font-weight:800; }
  .zone-tile[aria-pressed="true"] span.failed { color:#fff; background:#c0392b; border-radius:10px; padding:0 8px; display:inline-block; }
  .zone-tile[aria-pressed="true"] { background:var(--pink); color:#fff; }
  .cities { display:flex; flex-wrap:wrap; gap:8px; margin:-4px 0 18px; }
  .city-tab { background:var(--card); border:1px solid var(--pink); color:var(--pink); border-radius:20px; padding:5px 14px; font-size:14px; font-weight:800; }
  .city-tab small { margin-left:6px; font-size:14px; font-weight:900; opacity:1; }
  .city-tab[aria-pressed="true"] { background:var(--pink); color:#fff; }
  .tablewrap { overflow-x:auto; padding:4px 14px 16px; }
  table.balls { width:100%; border-collapse:collapse; table-layout:fixed; min-width:680px; }
  table.balls th { font-size:11px; letter-spacing:.06em; text-transform:uppercase; color:var(--muted); padding:8px 10px; border-bottom:2px solid var(--line); text-align:center; }
  table.balls td { padding:12px 10px; border-bottom:1px solid var(--line); vertical-align:middle; text-align:center; }
  table.balls th:nth-child(1), table.balls td:nth-child(1) { width:9%; }
  table.balls th:nth-child(2), table.balls td:nth-child(2),
  table.balls th:nth-child(3), table.balls td:nth-child(3) { width:29%; }
  table.balls th:nth-child(4), table.balls td:nth-child(4) { width:33%; }
  table.balls .ballcell { font-size:22px; font-weight:800; color:var(--pink); }
  table.balls tr.oldtake { opacity:.5; filter:grayscale(1); }
  table.balls .ballcell small { display:block; font-size:11px; font-weight:700; color:var(--muted); }
  table.balls video, table.balls .novideo { display:block; width:100%; max-width:200px; margin:0 auto; aspect-ratio:4/5; border-radius:8px; }
  .manual { display:flex; gap:6px; justify-content:center; margin-top:8px; flex-wrap:wrap; }
  .manual input { width:96px; padding:6px 8px; border:1px solid var(--line); border-radius:8px; font:inherit; font-size:13px; }
  .manual button { padding:6px 12px; font-size:13px; }
  table.balls .resultcell .speed { font-size:30px; }
  .citybox { margin-bottom:26px; }
  .cityhead { display:flex; align-items:flex-end; gap:12px; flex-wrap:wrap; padding:0 2px 10px; border-bottom:2px solid var(--pink); }
  .cityhead .who { flex:1; min-width:180px; }
  .cityhead .who b { font-size:22px; } .cityhead .who span { font-size:13px; }
  .cityhead .kind { display:block; font-size:11px; font-weight:800; letter-spacing:.1em; text-transform:uppercase; color:var(--pink); }
  .playerlist { margin-top:8px; }
  .rowgrid { display:grid; grid-template-columns:60px 90px minmax(160px,1fr) repeat(4, 96px) 130px; align-items:center; gap:12px; }
  .colhead { padding:8px 16px; background:var(--card2); border-radius:10px; font-size:12px; font-weight:800; letter-spacing:.04em; text-transform:uppercase; color:var(--muted); }
  .colhead span:nth-child(n+4) { text-align:center; }
  .head.rowgrid .sno { width:30px; height:30px; border-radius:50%; background:var(--pink); color:#fff; display:grid; place-items:center; font-weight:800; font-size:13px; }
  .head.rowgrid .pid { font-weight:700; font-variant-numeric:tabular-nums; }
  .head.rowgrid .num { justify-self:center; min-width:44px; text-align:center; padding:3px 12px; border-radius:20px; background:var(--card2); border:1px solid var(--line); font-size:14px; font-weight:800; }
  .head.rowgrid .num.zero { background:none; border-color:transparent; color:var(--muted); font-weight:600; }
  .head.rowgrid .num.ok { color:var(--green); border:2px solid var(--green); background:none; }
  .head.rowgrid .num.wait { color:#9a6a00; border:2px solid #e3a914; background:#fff6dc; }
  .head.rowgrid .nr { justify-self:center; display:flex; flex-direction:column; align-items:center; gap:3px; }
  .head.rowgrid .nr small { font-size:11px; font-weight:700; color:#c0392b; text-align:center; overflow-wrap:anywhere; }
  .head.rowgrid .nr.ok small { color:var(--green); }
  .head.rowgrid .nr.wait small { color:#9a6a00; }
  .head.rowgrid .nr.plain small { color:var(--muted); }
  .head.rowgrid .num.bad { color:#fff; background:#c0392b; border:2px solid #c0392b; }
  .rowgrid.hasloc { grid-template-columns:60px 90px minmax(120px,1fr) minmax(160px,1.3fr) repeat(4, 96px) 130px; }
  .rowgrid.hasloc.hascat { grid-template-columns:60px 90px minmax(120px,1fr) minmax(160px,1.3fr) 80px repeat(4, 96px) 130px; }
  .head.rowgrid .cat { justify-self:center; font-weight:800; font-size:13px; }
  .colhead.hasloc span:nth-child(4) { text-align:left; }
  .head.rowgrid .loc { font-weight:600; font-size:13px; overflow-wrap:anywhere; }
  .rowgrid > * { min-width:0; }
  .head.rowgrid .who b, .head.rowgrid .who span { overflow-wrap:anywhere; }
  @media (max-width:960px) {
    .rowgrid { grid-template-columns:40px 64px minmax(0,1fr) repeat(4, 62px) 92px; gap:8px; }
    .colhead { padding:8px 10px; font-size:10px; letter-spacing:0; }
  }
  @media (max-width:1180px) {      /* the All cities table (with Location) needs the compact columns from here down */
    .rowgrid.hasloc { grid-template-columns:40px 64px minmax(0,1fr) minmax(0,1.2fr) repeat(4, 62px) 92px; gap:8px; }
    .rowgrid.hasloc.hascat { grid-template-columns:40px 64px minmax(0,1fr) minmax(0,1.2fr) 52px repeat(4, 62px) 92px; }
    .colhead.hasloc { padding:8px 10px; font-size:10px; letter-spacing:0; }
  }
  .pidm { display:none; }
  @media (min-width:701px) { .hasloc .who span.v { display:none; } }     /* the Location column shows it on wide screens */
  @media (max-width:700px) {
    /* phone: the player id moves under the name and the location under it, so the name gets room */
    .rowgrid, .rowgrid.hasloc, .rowgrid.hasloc.hascat { grid-template-columns:28px minmax(0,1fr) repeat(4, 40px) 52px; gap:4px; }
    .head.rowgrid > .cat, .colhead.hascat > span:nth-child(5) { display:none; }   /* phone: the category goes next to the ID under the name */
    .head.rowgrid > .pid, .head.rowgrid > .loc { display:none; }
    .colhead.rowgrid > span:nth-child(2), .colhead.hasloc > span:nth-child(4) { display:none; }
    .colhead { padding:8px 6px; font-size:8px; letter-spacing:0; overflow-wrap:normal; word-break:normal; }
    .playerlist .head.rowgrid { padding:12px 6px; }
    .head.rowgrid .sno { width:24px; height:24px; font-size:11px; }
    .head.rowgrid .num { min-width:26px; padding:2px 5px; font-size:12px; }
    .head.rowgrid .who b { font-size:14px; overflow-wrap:anywhere; }
    .head.rowgrid .who span { font-size:11px; overflow-wrap:anywhere; }
    .head.rowgrid .who .pidm { display:block; font-weight:700; color:var(--muted); }
    .head.rowgrid .nr small { font-size:9px; }
  }
  .playerlist .plabel { font-size:11px; font-weight:800; letter-spacing:.08em; text-transform:uppercase; color:var(--muted); padding:6px 2px; }
  .playerlist .player { background:none; border:0; border-bottom:1px solid var(--line); border-radius:0; box-shadow:none; margin:0; }
  .playerlist .player .head { padding:12px 2px; }
  .playerlist .avatar { width:34px; height:34px; font-size:14px; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(min(420px,100%),1fr)); gap:14px; padding:4px 14px 16px; }
  .video { background:var(--card2); border:1px solid var(--line); border-radius:12px; overflow:hidden; display:flex; flex-direction:column; min-width:0; }
  video, .novideo { width:100%; aspect-ratio:4/5; background:#000; display:block; }
  .novideo { display:grid; place-items:center; color:var(--muted); }
  .tabs { display:flex; border-bottom:1px solid var(--line); }
  .tabs button { flex:1; border:0; border-radius:0; background:none; color:var(--muted); font-size:13px; font-weight:600; padding:9px; }
  .tabs button[aria-pressed="true"] { color:var(--accent); box-shadow:inset 0 -2px 0 var(--pink); }
  .info { padding:12px; }
  .speed { font-size:28px; font-weight:800; line-height:1.1; } .speed small { font-size:13px; color:var(--muted); font-weight:600; }
  .badge { display:inline-block; border-radius:6px; padding:1px 8px; font-size:11px; font-weight:700; margin-right:4px; border:1px solid var(--line); color:var(--muted); }
  .badge.ok { color:var(--green); border-color:var(--green); }
  .badge.wait { color:#9a6a00; border-color:#d9a400; background:#fff8e1; }
  .badge.bad { color:#c0392b; border-color:#c0392b; background:#fdecea; }
  .resultlabel { font-size:11px; font-weight:800; letter-spacing:.06em; text-transform:uppercase; color:var(--muted); margin-bottom:2px; }
  .count.wait { color:#9a6a00; border-color:#d9a400; background:#fff8e1; }
  .muted { color:var(--muted); font-size:12px; margin-top:6px; }
  .warn { color:var(--red); font-size:12px; margin-top:6px; }
  .more { display:block; margin:0 auto 16px; background:var(--card2); color:var(--accent); border-color:var(--line); }
  .stat, .player, .login, header { box-shadow:0 1px 3px rgba(20,33,58,.07); }
  .top-player { position:relative; min-height:0; background:linear-gradient(180deg,#dce7f5,#fff); border:3px solid #9aabc2; border-radius:24px; padding:10px 10px 16px; display:flex; flex-direction:column; align-items:center; text-align:center; overflow:hidden; box-shadow:0 8px 20px rgba(20,33,58,.12); }
  .top-player.rank-1 { min-height:0; background:linear-gradient(180deg,#f5c43b,#fff5d8); border-color:#e3a914; }
  .top-player.rank-3 { background:linear-gradient(180deg,#bd6f2e,#fff0df); border-color:#b96929; }
  .top-player .rank { position:absolute; top:18px; right:16px; border:2px solid rgba(255,255,255,.85); border-radius:24px; padding:7px 15px; color:#17294b; background:rgba(255,255,255,.75); font-size:16px; font-weight:800; }
  .top-player .score { align-self:flex-start; border:2px solid #fff; border-radius:22px; padding:7px 13px; color:#17294b; background:rgba(255,255,255,.78); font-size:13px; font-weight:800; }
  .top-player .crown { width:155px; height:96px; object-fit:contain; margin:0 0 2px; filter:drop-shadow(0 4px 2px rgba(0,0,0,.2)); }
  .top-player .rank-badge { position:absolute; top:16px; right:16px; z-index:2; min-width:58px; padding:7px 12px; border:2px solid rgba(255,255,255,.9); border-radius:22px; background:rgba(255,255,255,.82); color:#15284c; font-size:16px; font-weight:900; box-shadow:0 3px 8px rgba(0,0,0,.14); }
  .top-player.rank-1 .rank-badge { background:#fff1bd; color:#8b5a00; }
  .top-player.rank-3 .rank-badge { background:#ffe0c2; color:#8b4c1c; }
  .top-player .initials { width:96px; height:96px; display:grid; place-items:center; border:6px solid rgba(255,255,255,.9); outline:4px solid #b9c7d8; border-radius:50%; background:#fff; color:#102454; font-size:30px; font-weight:900; font-style:italic; box-shadow:0 5px 10px rgba(0,0,0,.15); }
  .top-player.rank-1 .initials { outline-color:#e5aa15; }
  .top-player.rank-3 .initials { outline-color:#bd6d2c; }
  .top-player b { display:block; margin-top:14px; max-width:100%; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; font-size:20px; }
  .top-player .role { margin-top:7px; border-radius:18px; padding:5px 17px; color:#fff; background:#263b61; font-size:11px; font-weight:800; letter-spacing:.04em; }
  .top-player.rank-1 .role { background:#a66e00; }
  .top-player.rank-3 .role { background:#8d4d1d; }
  .top-player small { display:block; color:#34476a; font-size:14px; margin-top:7px; }
  .top-player .player-meta { display:flex; align-items:baseline; justify-content:center; gap:14px; flex-wrap:wrap; margin-top:7px; }
  .top-player .player-meta small { margin-top:0; }
  .top-player .player-meta { flex-direction:column; align-items:center; gap:2px; }
  .top-player .player-meta .top-speed { margin-top:0; font-size:30px; line-height:1.1; color:var(--pink); }
  .top-player .top-speed { margin-top:8px; color:#17294b; font-size:25px; font-weight:900; }
  .top-player video, .top-player .novideo { width:100%; height:auto; margin-top:0; aspect-ratio:4/5; border-radius:16px; object-fit:cover; background:#111; box-shadow:0 4px 12px rgba(0,0,0,.18); }
  /* Wide screens: 10 cards a row, so the top 20 fit in 2 rows (ranks 1-10, then 11-20) */
  @media (min-width:1101px) {
    .stats { grid-template-columns:repeat(10, minmax(0,1fr)); gap:10px; }
    .top-player { padding:6px 6px 10px; border-radius:16px; border-width:2px; }
    .top-player video, .top-player .novideo { border-radius:11px; }
    .top-player .rank-badge { top:10px; right:10px; min-width:0; padding:3px 8px; font-size:12px; }
    .top-player b { margin-top:8px; font-size:13px; }
    .top-player small { font-size:11px; margin-top:4px; }
    .top-player .player-meta .top-speed { font-size:17px; }
  }
  @media (max-width:900px) {
    .stats { grid-template-columns:repeat(3, minmax(0,1fr)); gap:10px; }
    .top-player { min-height:0; padding:8px 8px 14px; border-radius:20px; }
    .top-player video, .top-player .novideo { border-radius:13px; }
    .top-player.rank-1 { min-height:0; }
    .top-player .crown { width:120px; height:76px; }
    .top-player .initials { width:76px; height:76px; font-size:25px; }
    .top-player b { font-size:15px; }
    .top-player .role { padding:4px 9px; font-size:10px; }
  }
  @media (max-width:700px) {
    .wrap { padding-left:10px; padding-right:10px; }
    header .wrap { padding-top:10px; padding-bottom:10px; }
    header h1 { font-size:17px; }
    header img { width:54px; height:54px; }
    main.wrap { padding-top:12px; }
    .stats { grid-template-columns:1fr; gap:12px; }
    .top-player, .top-player.rank-1 { min-height:0; width:100%; max-width:390px; margin:0 auto; }
    .top-player.rank-1 { order:-1; }
    .top-player video, .top-player .novideo { aspect-ratio:1/1; }
    .top-player .rank-badge { top:14px; right:14px; min-width:0; padding:4px 10px; font-size:14px; }
    .top-player .player-meta .top-speed { font-size:26px; }
    .tools { flex-direction:column; }
    .datebar input[type=date] { flex:1; min-width:140px; }
    .tools button { width:100%; }
    .zones { grid-template-columns:repeat(2, minmax(0,1fr)); gap:8px; }
    .zone-tile { padding:9px 5px; border-radius:14px; }
    .zone-tile strong { font-size:28px; }
    .cities { gap:6px; }
    .city-tab { padding:5px 10px; }
    .grid { grid-template-columns:1fr; padding-left:6px; padding-right:6px; }
    .head { padding-left:10px; padding-right:10px; flex-wrap:wrap; }
    .head .who { flex:1 1 60%; }
    .head .tally { flex-basis:100%; justify-content:flex-start; }
    .tally { gap:3px; }
    .count { padding:3px 7px; }
  }
  @media (max-width:380px) {
    .zones { grid-template-columns:1fr; }
    .top-player { min-height:0; }
    .top-player .rank { top:12px; right:10px; padding:5px 10px; font-size:13px; }
    .top-player .score { font-size:11px; }
  }
</style>
<style>header { display:none !important; }</style>
</head>
<body>
<header>
  <div class="wrap">
    <h1>App Videos</h1>
    <a href="index.php">&larr; Back to staff</a>
  </div>
</header>

<main class="wrap">

  <section id="content">
    <div class="tools">
      <input type="search" id="search" placeholder="Search by player name, number, city or zone">
      <button type="button" id="refresh">Refresh</button>
    </div>
    <div class="datebar" id="datebar">
      <button type="button" class="chip" data-day="" aria-pressed="true">All dates</button>
      <button type="button" class="chip" data-day="today" aria-pressed="false">Today</button>
      <button type="button" class="chip" data-day="yesterday" aria-pressed="false">Yesterday</button>
      <input type="date" id="dayPick" aria-label="Pick a date">
      <div class="shown" id="dayShown"></div>
    </div>
    <div class="zones" id="zones"></div>
    <div class="cities" id="cities"></div>
    <div id="list"></div>
  </section>

  <div id="message" class="note error" role="status"></div>
</main>

<script src="../assets/js/app-plain-language.js"></script>
<script>
(function () {
  const PAGE_SIZE = 12;
  const $ = id => document.getElementById(id);
  const CSRF = '<?= e(csrf_token()) ?>';
  let data = null;
  const openState = {};
  let cityChoice = '';          // the chosen city ('' = all cities)
  let dayChoice = '';           // '' = every date, else 'YYYY-MM-DD' in this browser's own time zone

  // The day a video came in, in the viewer's own time zone (the server sends UTC)
  const pad = n => String(n).padStart(2, '0');
  const dayKey = d => d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
  const videoDay = v => { const d = v.uploaded_at ? new Date(v.uploaded_at) : null; return d && !isNaN(d) ? dayKey(d) : ''; };
  const dayOffset = n => { const d = new Date(); d.setDate(d.getDate() + n); return dayKey(d); };

  // Text is always set with textContent: names come from the player database
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // One ball = one table row: B1 | input video | output video | result
  function videoRow(v) {
    const row = el('tr');
    if (v.old) row.className = 'oldtake';
    const takeWord = v.take > 1 ? (v.take === 2 ? ' (retake)' : ' (retake ' + (v.take - 1) + ')') : '';
    const ballCell = el('td', 'ballcell', v.ball ? 'B' + v.ball : 'Ball');
    if (takeWord) ballCell.append(el('small', '', takeWord.trim()));
    row.append(ballCell);
    [v.input_url, v.output_url].forEach(url => {
      const cell = el('td', 'videocell');
      if (url) {
        const player = el('video');
        player.controls = true;
        player.playsInline = true;
        player.preload = 'metadata';
        player.src = url + '#t=0.5';      // shows a frame as the thumbnail
        cell.append(player);
      } else {
        cell.append(el('div', 'novideo', 'Not ready'));
      }
      row.append(cell);
    });

    // Result: its speed, and in words where it stands (Pending / Processing / Failed / Done)
    const info = el('td', 'resultcell');
    const hasSpeed = typeof v.speed_kmh === 'number';
    const state = {
      PENDING: ['Pending', 'wait', 'Waiting in line…'],
      QUEUED: ['Pending', 'wait', 'Waiting in line…'],
      PROCESSING: ['Processing', 'wait', 'Working out the speed…'],
      FAILED: ['Failed', 'bad', 'Could not be checked'],
    }[v.status] || (hasSpeed ? ['Done', 'ok', ''] : ['Speed not read', 'bad', 'No speed available']);
    const speed = el('div', 'speed');
    if (hasSpeed) speed.append(v.speed_kmh.toFixed(1) + ' ', el('small', '', 'km/h'));
    else speed.append(el('small', '', state[2]));
    const badges = el('div');
    badges.append(el('span', 'badge ' + state[1], state[0]));
    const typeWords = { MEASURED: 'Measured', ESTIMATED: 'Estimated', MANUAL: 'Entered by hand' };
    if (hasSpeed && typeWords[v.speed_type]) badges.append(el('span', 'badge', typeWords[v.speed_type]));
    if (v.counted) badges.append(el('span', 'badge ok', '\u2714 Counted'));
    else if (v.old) badges.append(el('span', 'badge', 'Old take'));
    info.append(speed, badges);
    // Any finished ball: type its speed here (no speed read, or a wrong one to correct), it is saved on the website (ranking and report card follow)
    if (v.player_id && v.ball && !v.old && !['PENDING', 'QUEUED', 'PROCESSING', 'FAILED'].includes(v.status)) {
      const form = el('form', 'manual');
      const input = el('input');
      input.type = 'number'; input.step = '0.1'; input.min = '30'; input.max = '160';
      input.placeholder = 'Speed km/h'; input.required = true; if (hasSpeed) input.value = v.speed_kmh.toFixed(1); input.setAttribute('aria-label', 'Speed in km/h');
      const save = el('button', '', hasSpeed ? 'Change speed' : 'Save speed');
      save.type = 'submit';
      const note = el('div', 'muted');
      form.append(input, save);
      form.onsubmit = async event => {
        event.preventDefault();
        save.disabled = true; note.textContent = 'Saving…';
        try {
          const response = await fetch('app_videos.php?a=save', {
            method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF': CSRF },
            body: JSON.stringify({ player_id: v.player_id, ball: v.ball, speed_kmh: Number(input.value) }) });
          const body = await response.json();
          if (!response.ok) throw new Error(body.message || 'Could not save the speed.');
          await load();
        } catch (error) { note.textContent = error.message; save.disabled = false; }
      };
      info.append(form, note);
    }
    if (v.placeholder && v.speed_type !== 'MANUAL') info.append(el('div', 'warn', 'We could not see the ball clearly, so this speed is only a guess and not a real measurement.'));
    if (v.message && !v.placeholder) info.append(el('div', 'muted', PlainText.speedNote(v.message)));
    if (v.uploaded_at) info.append(el('div', 'muted', new Date(v.uploaded_at).toLocaleString()));
    row.append(info);
    return row;
  }

  // How many of a player's videos came in, are still being worked on, failed, got a speed, or finished without one.
  function summary(videos) {
    videos = videos.filter(v => !v.old);        // old bad takes do not count as problems: only the take that counts, or the newest one
    const pending = v => v.status === 'PENDING' || v.status === 'QUEUED';
    const working = v => v.status === 'PROCESSING';
    const hasSpeed = v => typeof v.speed_kmh === 'number';
    const done = videos.filter(v => !pending(v) && !working(v) && v.status !== 'FAILED');
    return [
      ['Videos', videos.length, ''],
      ['Speed read', done.filter(hasSpeed).length, 'ok'],
      ['Pending', videos.filter(pending).length, 'wait'],
      ['Processing', videos.filter(working).length, 'wait'],
      ['Failed', videos.filter(v => v.status === 'FAILED').length, 'bad'],
      ['Speed not read', done.filter(v => !hasSpeed(v)).length, 'bad'],
    ];
  }

  // "SURAT", "surat" and "Surat " are one city
  function tidy(text) {
    return String(text || '').trim().replace(/\s+/g, ' ').toLowerCase().replace(/(^|[\s-])(\w)/g, (m, a, b) => a + b.toUpperCase());
  }

  // B1, B2, B3 ... in ball order (oldest first when a number is missing)
  function byBall(videos) {
    return [...videos].sort((a, b) => (a.ball || 1e9) - (b.ball || 1e9) || String(a.uploaded_at).localeCompare(String(b.uploaded_at)));
  }

  function tallyEl(videos, hide = [], showBalls = false) {
    videos = videos.filter(v => !v.old);
    const tally = el('div', 'tally');
    summary(videos).forEach(([label, n, kind]) => {
      if (hide.includes(label)) return;
      if (n === 0 && kind) return;            // hide empty problem counts, always show the total
      const chip = el('span', 'count' + (kind ? ' ' + kind : ''), label);
      // On a player's row the chips name the balls: "Speed read B1, B3", "Failed B2", "Speed not read B5"
      const hasSpeed = v => typeof v.speed_kmh === 'number';
      const open = v => ['PENDING', 'QUEUED', 'PROCESSING'].includes(v.status);
      const badBalls = showBalls !== true ? [] : label === 'Failed' ? videos.filter(v => v.status === 'FAILED')
        : label === 'Speed not read' ? videos.filter(v => !open(v) && v.status !== 'FAILED' && !hasSpeed(v))
        : label === 'Speed read' ? videos.filter(v => !open(v) && v.status !== 'FAILED' && hasSpeed(v)) : [];
      const names = byBall(badBalls).map(v => v.ball ? 'B' + v.ball : 'Ball').join(', ');
      chip.append(el('b', '', names || String(n)));
      tally.append(chip);
    });
    return tally;
  }

  // A zone or a city: its head shows the totals of every video below it; the body holds what is inside it.
  function folder(key, avatar, title, subtitle, videos, build, openByDefault, level) {
    const box = el('div', 'player folder ' + level);
    const head = el('button', 'head');
    head.type = 'button';
    const who = el('div', 'who');
    who.append(el('b', '', title), el('span', '', subtitle));
    head.append(el('div', 'avatar ' + level, avatar), who, tallyEl(videos));
    const body = el('div', 'inside');
    let built = false;
    const setOpen = open => {
      openState[key] = open;
      body.hidden = !open;
      head.setAttribute('aria-expanded', String(open));
      if (open && !built) { built = true; build(body); }
    };
    head.onclick = () => setOpen(body.hidden);
    box.append(head, body);
    setOpen(key in openState ? openState[key] : openByDefault);
    return box;
  }

  function group(key, avatar, title, subtitle, videos, openByDefault, cols) {
    const box = el('div', 'player');
    const head = el('button', 'head');
    head.type = 'button';
    if (cols) {
      // A row of the players table: # | Player ID | Player name | Videos | Speed read | Pending | Failed | Speed not read
      const s = summary(videos);
      const n = label => s.find(x => x[0] === label)[1];
      const num = (value, kind) => el('span', 'num' + (value && kind ? ' ' + kind : (value ? '' : ' zero')), String(value));
      // A count with its balls under it (B1, B2, B3), the same in every column
      const open = v => ['PENDING', 'QUEUED', 'PROCESSING'].includes(v.status);
      const hasSpeed = v => typeof v.speed_kmh === 'number';
      const tests = {
        all: () => true,
        read: v => !open(v) && v.status !== 'FAILED' && hasSpeed(v),
        wait: open,
        failed: v => v.status === 'FAILED',
        notread: v => !open(v) && v.status !== 'FAILED' && !hasSpeed(v),
      };
      const withBalls = (vs, kind, test) => {
        const mine = byBall(vs.filter(v => !v.old).filter(tests[test]));
        const cell = el('span', 'nr ' + (kind || 'plain'));
        cell.append(num(mine.length, kind));
        if (mine.length) cell.append(el('small', '', mine.map(v => v.ball ? 'B' + v.ball : 'Ball').join(', ')));
        return cell;
      };
      const name = el('div', 'who');
      name.append(el('b', '', title));
      if (cols.venue) name.append(el('span', cols.location !== undefined ? 'v' : '', cols.venue));   // All cities has a Location column on wide screens, so there the venue shows under the name on phones only
      name.append(el('span', 'pidm', 'ID ' + cols.id + (cols.category ? ' \u2022 ' + cols.category : '')));                                                // the player id under the name (phones; the ID column is hidden there)
      head.classList.add('rowgrid');
      if (cols.category !== undefined) head.classList.add('hascat');
      if (cols.location !== undefined) head.classList.add('hasloc');   // All cities: a Location column after the name
      head.append(el('span', 'sno', avatar), el('span', 'pid', cols.id), name,
        ...(cols.location !== undefined ? [el('span', 'loc', cols.location)] : []),   // City, then where the video was taken
        ...(cols.category !== undefined ? [el('span', 'cat', cols.category || '\u2014')] : []),   // age category (U15 / U19 / U23)
        withBalls(videos, '', 'all'), withBalls(videos, 'ok', 'read'), withBalls(videos, 'wait', 'wait'),
        withBalls(videos, 'bad', 'failed'), withBalls(videos, 'bad', 'notread'));
    } else {
      const who = el('div', 'who');
      who.append(el('b', '', title), el('span', '', subtitle));
      const tally = tallyEl(videos, [], true);      // a player's row names the balls: speed read, failed, speed not read
      head.append(el('div', 'avatar', avatar), who, tally);
    }
    const body = el('div');
    const grid = el('div', 'tablewrap');
    const table = el('table', 'balls');
    const headRow = el('tr');
    ['Ball', 'Input video', 'Output video', 'Result'].forEach(h => headRow.append(el('th', '', h)));
    const thead = el('thead');
    thead.append(headRow);
    const tbody = el('tbody');
    table.append(thead, tbody);
    grid.append(table);
    const more = el('button', 'more', 'Show more');
    more.type = 'button';
    let shown = 0;
    const addPage = () => {
      videos.slice(shown, shown + PAGE_SIZE).forEach(v => tbody.append(videoRow(v)));
      shown = Math.min(shown + PAGE_SIZE, videos.length);
      more.hidden = shown >= videos.length;
    };
    more.onclick = addPage;
    body.append(grid, more);
    const setOpen = open => {
      openState[key] = open;
      body.hidden = !open;
      head.setAttribute('aria-expanded', String(open));
      if (open && !shown) addPage();
    };
    head.onclick = () => setOpen(body.hidden);
    box.append(head, body);
    setOpen(key in openState ? openState[key] : openByDefault);
    return box;
  }

  // Highlights the chosen date and says how many videos came in on it
  function renderDayBar(players, legacy) {
    const today = dayOffset(0), yesterday = dayOffset(-1);
    document.querySelectorAll('#datebar .chip').forEach(chip => {
      const day = { '': '', today, yesterday }[chip.dataset.day];
      chip.setAttribute('aria-pressed', String(day === dayChoice));
    });
    $('dayPick').value = dayChoice;
    const total = players.reduce((n, p) => n + p.videos.length, 0) + legacy.length;
    const label = dayChoice === today ? 'Today' : dayChoice === yesterday ? 'Yesterday'
      : new Date(dayChoice + 'T00:00:00').toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
    $('dayShown').textContent = dayChoice
      ? label + ': ' + total + (total === 1 ? ' video' : ' videos') + ' from ' + players.length + (players.length === 1 ? ' player' : ' players')
      : '';
  }

  function render() {
    const query = $('search').value.trim().toLowerCase();
    const onDay = v => !dayChoice || videoDay(v) === dayChoice;
    const players = data.players
      .filter(p => !query || [p.player_id, p.name, p.city, p.zone].join(' ').toLowerCase().includes(query))
      .map(p => dayChoice ? { ...p, videos: p.videos.filter(onDay) } : p)
      .filter(p => !dayChoice || p.videos.length);          // on a chosen date, only players who sent videos that day
    const legacy = data.legacy.filter(onDay);
    const list = $('list');
    list.replaceChildren();
    // One tile per city: how many players, how many videos, how many failed.
    const cities = new Map();
    players.forEach(p => {
      const city = tidy(p.city) || 'City not known';
      if (!cities.has(city)) cities.set(city, []);
      cities.get(city).push(p);
    });
    const byName = (a, b) => a.localeCompare(b);
    const all = ps => ps.flatMap(p => p.videos);
    const plural = (n, one, many) => n + ' ' + (n === 1 ? one : many);
    const failedIn = ps => all(ps).filter(v => v.status === 'FAILED').length;
    const cityNames = [...cities.keys()].sort(byName);
    if (cityChoice && !cities.has(cityChoice)) cityChoice = '';

    const zonesBox = $('zones');
    zonesBox.replaceChildren();
    [['', 'All cities', players], ...cityNames.map(c => [c, c, cities.get(c)])].forEach(([city, label, cityPlayers]) => {
      const videos = all(cityPlayers);
      const failed = failedIn(cityPlayers);
      const notRead = summary(videos).find(x => x[0] === 'Speed not read')[1];     // finished videos with no speed
      const tile = el('button', 'zone-tile');
      tile.type = 'button';
      tile.setAttribute('aria-pressed', String(city === cityChoice));
      tile.append(
        el('b', '', label),
        el('strong', '', String(cityPlayers.length)),
        el('span', '', plural(videos.length, 'video', 'videos')),
        el('span', failed ? 'failed' : '', failed + ' failed'),
        el('span', '', 'Speed not read ' + notRead));
      tile.title = plural(cityPlayers.length, 'player', 'players') + ' \u2022 ' + plural(videos.length, 'video', 'videos') + ' \u2022 ' + failed + ' failed \u2022 ' + notRead + ' speed not read';
      tile.onclick = () => { cityChoice = city; render(); };
      zonesBox.append(tile);
    });
    $('cities').replaceChildren();

    const chosen = cityChoice ? [cityChoice, cities.get(cityChoice)] : (players.length ? ['All cities', players] : null);   // All cities lists every player
    if (chosen) {
      const [city, cityPlayers] = chosen;
      const zoneText = [...new Set(cityPlayers.map(p => tidy(p.zone)).filter(Boolean))].join(', ');
      // The city is a banner; its players sit below it, indented and labelled
      const box = el('div', 'citybox');
      const banner = el('div', 'cityhead');
      const who = el('div', 'who');
      who.append(el('small', 'kind', 'City'), el('b', '', city), el('span', '', (zoneText ? zoneText + ' zone \u2022 ' : '') + plural(cityPlayers.length, 'player', 'players')));
      banner.append(who, tallyEl(all(cityPlayers), ['Speed read', 'Pending', 'Processing']));   // total, plus the problem counts when there are any
      const playerBox = el('div', 'playerlist');
      playerBox.append(el('div', 'plabel', (cityChoice ? 'Players in ' + city : 'Players in all cities') + ' (' + cityPlayers.length + ')'));
      const colHead = el('div', 'colhead rowgrid hasloc hascat');
      ['Sl.no', 'Player ID', 'Player name', 'Location', 'Category', 'Videos', 'Speed read', 'Pending', 'Failed', 'Speed not read'].forEach(h => colHead.append(el('span', '', h)));
      playerBox.append(colHead);
      cityPlayers.forEach((p, index) => playerBox.append(group('p' + p.player_id,
        String(index + 1),      // serial number in the city
        p.name || 'Player',
        '',
        byBall(p.videos), false,    // its videos load only when the admin opens the player
        { id: p.player_id, venue: p.venue, location: p.venue || '\u2014', category: p.category || '' })));
      box.append(banner, playerBox);
      list.append(box);
    } else if (cityNames.length) {
      list.append(el('div', 'note', 'Choose a city above to see its players and videos.'));
    }
    if (!query && legacy.length) {
      list.append(group('legacy', '?', 'Older app uploads', 'These were sent without a player number', legacy, !players.length));
    }
    if (!list.children.length) list.append(el('div', 'note', dayChoice ? 'No videos came in on this date.' : query ? 'No players found.' : 'No videos yet.'));
    renderDayBar(players, legacy);

    const count = data.players.reduce((n, p) => n + p.videos.length, 0);
  }

  async function load() {
    $('message').textContent = '';
    $('refresh').textContent = 'Loading…';
    try {
      const response = await fetch('app_videos.php?a=data', { cache: 'no-store' });
      const body = await response.json();
      if (!response.ok) {
        if (response.status === 401) {
          $('content').hidden = true;
        }
        throw new Error(PlainText.problem(body.message, 'We could not load the videos. Please try again.'));
      }
      data = body;
      $('content').hidden = false;
      render();
    } catch (error) {
      $('message').textContent = PlainText.problem(error && error.message, 'We could not load the videos. Please try again.');
    } finally {
      $('refresh').textContent = 'Refresh';
    }
  }

  $('refresh').addEventListener('click', load);
  document.querySelectorAll('#datebar .chip').forEach(chip => chip.addEventListener('click', () => {
    dayChoice = { '': '', today: dayOffset(0), yesterday: dayOffset(-1) }[chip.dataset.day];
    cityChoice = '';
    data && render();
  }));
  $('dayPick').addEventListener('change', e => { dayChoice = e.target.value; cityChoice = ''; data && render(); });
  $('search').addEventListener('input', () => data && render());
  load();
})();
</script>
</body>
</html>
