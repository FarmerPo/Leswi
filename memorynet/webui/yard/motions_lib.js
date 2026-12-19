// The motions she has (2026-11-05). Data only -- this is the shape members write their own in.
//  layer 'base': what she does underneath (standing, walking...); everything else is an action on top.
//  kind 'words': key moments in joint words (see 身体和动作说明（给成员）.md); 'lib': a clip from the motion library.
//  hold: stays in the last pose until told otherwise, then plays back to stand up.   loop: repeats until stopped.
//  then: what follows when it ends (sit down -> sitting).   exit: what plays when it is stopped (sitting -> stand up).
//  mask 'upper': a library clip that only takes her upper body (she can talk while walking).
// Ways of walking (user: "her walk isn't ladylike at all"): numbers that shape a library walk. Each member can have her own.
//  步幅 how long the steps are (1 = as the library)   脚往里 feet toward her middle line, degrees (walking on one line)
//  摆臂 how much the arms swing (1 = as the library)  胳膊离身 arms held out from her sides, degrees   小臂弯 elbows soft, degrees
//  扭胯 hips turning and swaying with the steps, degrees   重心 how far her weight moves over the foot she stands on
//  幅度 how much the body sways, sinks and turns (1 = as the library)   大腿最多 a thigh never swings forward past this, degrees
//  (v2.7's rule: it stays under the skirt)
export const STYLES = {
  淑女:   { 步幅: 0.72, 脚往里: 5, 摆臂: 0.4, 胳膊离身: 6, 小臂弯: 20, 扭胯: 6, 重心: 0.35 },
  淑女跑: { 步幅: 0.85, 脚往里: 3, 摆臂: 0.6, 胳膊离身: 12, 小臂弯: 35, 扭胯: 3, 重心: 0.2 },
  // (user: "no big movements; elegant, ladylike" -- the library's own motion underneath, kept small, with v2.7's rules)
  // (round 5, from the YSM study: elbows always a little bent, arms turned in, chest held out, the head steady)
  //  胳膊内拧 arms turned in along themselves, degrees   挺胸 chest held out, degrees   头稳 how steady the head stays (0..1)
  //  头低 the head a little down, degrees
  优雅走: { 幅度: 0.6, 步幅: 0.75, 脚往里: 5, 摆臂: 0.5, 胳膊离身: 8, 小臂弯: 15, 胳膊内拧: 18, 挺胸: 3, 头稳: 0.85, 头低: 2,
            扭胯: 4, 重心: 0.3, 大腿最多: 28 },
  优雅跑: { 幅度: 0.85, 步幅: 0.8, 脚往里: 3, 摆臂: 0.5, 胳膊离身: 12, 小臂弯: 40, 胳膊内拧: 10, 头稳: 0.9, 头低: 0,
            扭胯: 2, 重心: 0.15, 大腿最多: 36 },
};
// Rehearsal only until body/furniture collision checks pass; not in the public action menu.
// Desk owns the seat; person.deskHands supplies the framework's world fingertip targets.
export const DESK_TYPING = { kind: 'words', len: 3.6, hold: true, deskTyping: true, chair: true, skirtFree: true, keys: [
    { t: 0, 坐到: '椅子', 坐到程度: 0, 脚着地: 0, 左腿前: 0, 右腿前: 0, 左膝弯: 0, 右膝弯: 0,
      左肩前: 0, 右肩前: 0, 左肘弯: 0, 右肘弯: 0, 头点: 0 },
    { t: 3.6, 坐到程度: 1, 脚着地: 1, 左腿前: 80, 右腿前: 80, 左膝弯: 85, 右膝弯: 85,
      左肩前: 25, 右肩前: 25, 左肘弯: 65, 右肘弯: 65, 头点: 6 } ] };
export const MOTIONS = {
  坐垫正坐: { kind: 'words', len: 2.4, hold: true, chair: true, skirtFree: true, seiza: true,
    keys: [{ t: 0, 坐到: '椅子', 坐到程度: 0 }, { t: 2.4, 坐到程度: 1 }] },
  // ---- underneath (from the motion library)
  // (round 4, user: "the old motions on the new body are stiff; no big movements; elegant, ladylike" -- the library's own
  //  motion underneath (its natural timing and bends), kept small, with v2.7's rules: arms out from her sides, a thigh never
  //  forward past the skirt, head and chest upright. The joints then follow a moment behind (motion.js, SOFT).)
  // (round 5, from the YSM study) standing: almost still, her weight on one foot, the other easing; now and then a little
  // scene -- a hand drifts to her cheek and she looks away, lost in thought; then her weight moves to the other foot.
  // (Breathing goes under everything by itself.)
  // (round 6, MMD study: the stance every pose grows from -- 重心 now moves her hips over one foot, tilts her pelvis ~9°
  //  and rests the other foot on its toes; the feet stay planted. The weight changes over in ~1.5 s.)
  // (quiet: the calm moment she holds while doing an action -- user: "every action had the idle's hand-to-head on it")
  待机: { layer: 'base', kind: 'words', len: 16, loop: true, quiet: 2, keys: [
    { t: 0, 重心: 0.75, 胸歪: 1.5, 挺胸: 2, 头歪: 3, 头转: 3, 头点: 0, 左肘弯: 8, 右肘弯: 10, 左手到: '左脸', 左手到程度: 0 },
    { t: 5.0, 重心: 0.75, 胸歪: 1.5, 头歪: 3, 头转: 3, 头点: 0, 左手到程度: 0 },
    { t: 6.4, 左手到程度: 0.85, 头点: 10, 头转: 16, 头歪: 6 },
    { t: 10.0, 左手到程度: 0.85, 头点: 11, 头转: 17, 头歪: 6 },
    { t: 11.2, 左手到程度: 0, 头点: 0, 头转: 3, 头歪: 3, 重心: 0.75 },
    { t: 12.7, 重心: -0.7, 胸歪: -1.5, 头歪: -3, 头转: -2 },
    { t: 14.6, 重心: -0.7, 胸歪: -1.5, 头歪: -3, 头转: -2 },
    { t: 16, 重心: 0.75, 胸歪: 1.5, 头歪: 3, 头转: 3, 头点: 0, 左手到程度: 0 } ] },
  蹲着:   { layer: 'base', kind: 'lib', clip: 'Crouch_Idle_Loop', style: { 幅度: 0.7 } },
  // (2026-11-05: these were motion capture -- Bandai Namco Research, CC BY-NC 4.0. 12-19, user: Leswi went open source
  //  under Apache 2.0, so the non-commercial motions were taken out and replaced by the library's own CC0 walks.) Only
  //  v2.7's light rules on top: a thigh never forward past the skirt, the arms a little out from her sides (sleeves), the
  //  head held fairly steady. (user: "the walk is as fast as a run" -- a slow stroll: played at 0.46, the same pace as before)
  女走:   { layer: 'base', kind: 'lib', clip: 'Walk_Formal_Loop', walk: true, rate: 0.46, style: { 大腿最多: 30, 胳膊离身: 6, 头稳: 0.5, 头低: 0, 脚往里: 3 } },
  女走B:  { layer: 'base', kind: 'lib', clip: 'Walk_Loop', walk: true, rate: 0.46, style: { 大腿最多: 30, 胳膊离身: 6, 头稳: 0.5, 头低: 0, 脚往里: 3 } },
  // (to compare: v2.7's way on the new body, and the library's walk untouched)
  旧版走路: { layer: 'base', kind: 'gait', clip: 'Walk_Loop', walk: true, maxFwd: 30, arm: 20, elbow: 14, out: 24, lean: 0.25, twist: 4 },
  原样走:   { layer: 'base', kind: 'lib', clip: 'Walk_Loop', walk: true },

  // ---- actions written in joint words (v2.7, kept as they were)
  挥手: { kind: 'words', len: 2.6, keys: [
    { t: 0, 右肩外: 0, 右肩前: 0, 右肘侧: 0, 头歪: 0 },
    { t: 0.45, 右肩外: 80, 右肩前: 25, 右肘侧: 90, 头歪: 7, 表情: 'smile' },
    { t: 0.7, 右肘侧: 110 }, { t: 0.95, 右肘侧: 70 }, { t: 1.2, 右肘侧: 110 }, { t: 1.45, 右肘侧: 70 }, { t: 1.7, 右肘侧: 90 },
    { t: 2.0, 右肩外: 80, 右肩前: 25, 头歪: 7 },
    { t: 2.6, 右肩外: 0, 右肩前: 0, 右肘侧: 0, 头歪: 0, 表情: 'calm' } ] },
  点头: { kind: 'words', len: 1.3, gaze: 0.3, keys: [
    { t: 0, 头点: 0 }, { t: 0.25, 头点: 16 }, { t: 0.5, 头点: 1 }, { t: 0.78, 头点: 12 }, { t: 1.3, 头点: 0 } ] },
  摇头: { kind: 'words', len: 1.5, gaze: 0.2, keys: [
    { t: 0, 头转: 0, 头歪: 0 }, { t: 0.25, 头转: 22, 头歪: 3 }, { t: 0.55, 头转: -22, 头歪: -3 }, { t: 0.85, 头转: 18, 头歪: 2 },
    { t: 1.1, 头转: -12 }, { t: 1.5, 头转: 0, 头歪: 0 } ] },
  拍手: { kind: 'words', len: 2.1, gaze: 0.8, keys: [
    { t: 0, 左肩前: 0, 右肩前: 0, 左肩外: 0, 右肩外: 0, 左肘弯: 0, 右肘弯: 0, 左手到: '合掌', 右手到: '合掌', 左手到程度: 0, 右手到程度: 0 },
    { t: 0.35, 左肩前: 40, 右肩前: 40, 左肩外: 18, 右肩外: 18, 左肘弯: 60, 右肘弯: 60, 左手到程度: 0.55, 右手到程度: 0.55, 表情: 'smile', 活跃: 0.6 },
    { t: 0.45, 左手到程度: 1, 右手到程度: 1 }, { t: 0.58, 左手到程度: 0.55, 右手到程度: 0.55 },
    { t: 0.70, 左手到程度: 1, 右手到程度: 1 }, { t: 0.83, 左手到程度: 0.55, 右手到程度: 0.55 },
    { t: 0.95, 左手到程度: 1, 右手到程度: 1 }, { t: 1.08, 左手到程度: 0.55, 右手到程度: 0.55 },
    { t: 1.20, 左手到程度: 1, 右手到程度: 1 }, { t: 1.33, 左手到程度: 0.55, 右手到程度: 0.55 },
    { t: 1.45, 左手到程度: 1, 右手到程度: 1 }, { t: 1.58, 左手到程度: 0.55, 右手到程度: 0.55 },
    { t: 1.7, 左肩前: 40, 右肩前: 40, 左肩外: 18, 右肩外: 18, 左肘弯: 60, 右肘弯: 60, 左手到程度: 0.4, 右手到程度: 0.4 },
    { t: 2.1, 左肩前: 0, 右肩前: 0, 左肩外: 0, 右肩外: 0, 左肘弯: 0, 右肘弯: 0, 左手到程度: 0, 右手到程度: 0, 表情: 'calm', 活跃: 0.2 } ] },
  托腮: { kind: 'words', len: 1.0, hold: true, keys: [
    { t: 0, 右手到: '下巴', 右手到程度: 0, 头歪: 0, 头点: 0 },
    { t: 1.0, 右手到: '下巴', 右手到程度: 1, 头歪: -8, 头点: 4 } ] },
  转圈: { kind: 'words', len: 2.4, keys: [
    { t: 0, 全身转: 0, 左肩外: 0, 右肩外: 0, 左膝弯: 0, 右膝弯: 0, 活跃: 0.3 },
    { t: 0.3, 左肩外: 28, 右肩外: 28, 活跃: 1.2, 表情: 'smile' },
    { t: 0.45, 左膝弯: 22 }, { t: 0.65, 左膝弯: 0, 右膝弯: 0 }, { t: 0.85, 右膝弯: 22 }, { t: 1.05, 左膝弯: 0, 右膝弯: 0 },
    { t: 1.25, 左膝弯: 22 }, { t: 1.45, 左膝弯: 0, 右膝弯: 0 }, { t: 1.65, 右膝弯: 22 }, { t: 1.85, 左膝弯: 0, 右膝弯: 0 },
    { t: 2.0, 全身转: 360, 左肩外: 28, 右肩外: 28 },
    { t: 2.4, 全身转: 360, 左肩外: 0, 右肩外: 0, 活跃: 0.2, 表情: 'calm' } ] },
  趴地上: { kind: 'words', len: 2.8, hold: true, skirtFree: true, keys: [
    { t: 0, 全身前后: 0, 左腿前: 0, 右腿前: 0, 左膝弯: 0, 右膝弯: 0, 弯腰: 0, 头点: 0, 左手到程度: 0, 右手到程度: 0, 下沉: 0 },
    { t: 0.7, 左腿前: 45, 右腿前: 45, 左膝弯: 90, 右膝弯: 90, 弯腰: 25, 下沉: 0.3 },
    { t: 1.5, 全身前后: 45, 左腿前: 30, 右腿前: 30, 左膝弯: 95, 右膝弯: 95, 弯腰: 20, 头点: -20, 左肩前: 60, 右肩前: 60, 下沉: 0.6 },
    // (11-05, user: "lying down, legs straight -- bent up they go right through; the tail should come down with gravity";
    //  and she now comes down to the floor -- 下沉 -- instead of lying in the air at hip height)
    { t: 2.8, 全身前后: 86, 左腿前: 0, 右腿前: 0, 左腿外: 3, 右腿外: 3, 左膝弯: 0, 右膝弯: 0, 弯腰: 0, 头点: -62, 左手到: '下巴', 右手到: '下巴', 左手到程度: 1, 右手到程度: 1, 下沉: 0.9 } ] },
  // v2.7's three idle moods, written down in joint words (they were code before)
  张望: { kind: 'words', len: 8, loop: true, keys: [
    { t: 0, 头转: 0, 全身转: 0, 头点: 0 }, { t: 1, 头转: 38, 全身转: 6, 头点: 3, 头歪: 3 }, { t: 3, 头转: 38, 全身转: 6, 头歪: 3 },
    { t: 4, 头转: -38, 全身转: -6, 头歪: -3 }, { t: 6, 头转: -38, 全身转: -6, 头歪: -3 }, { t: 8, 头转: 0, 全身转: 0, 头点: 0, 头歪: 0 } ] },
  伸懒腰: { kind: 'words', len: 7, keys: [
    { t: 0, 左肩外: 0, 右肩外: 0, 左肩前: 0, 右肩前: 0, 左肘侧: 0, 右肘侧: 0, 头点: 0, 挺胸: 0, 翅膀后收: 0 },
    // (11-05, user: "too far" -- the fists came over and into her head. Now the arms go up and a little forward, out to the
    //  sides, the elbows soft, stopping short of the head; the head only tips back a little)
    { t: 2.4, 左肩外: 130, 右肩外: 130, 左肩前: 22, 右肩前: 22, 左肘侧: 12, 右肘侧: 12, 头点: -8, 挺胸: 4, 翅膀后收: -20, 活跃: 0.4 },
    { t: 4.2, 左肩外: 130, 右肩外: 130, 左肩前: 22, 右肩前: 22, 左肘侧: 12, 右肘侧: 12, 头点: -8, 挺胸: 4, 翅膀后收: -20 },
    { t: 7, 左肩外: 0, 右肩外: 0, 左肩前: 0, 右肩前: 0, 左肘侧: 0, 右肘侧: 0, 头点: 0, 挺胸: 0, 翅膀后收: 0, 活跃: 0.2 } ] },
  晃来晃去: { kind: 'words', len: 2.86, loop: true, keys: [
    { t: 0, 全身侧翻: 0, 左膝弯: 0, 右膝弯: 0, 头歪: 0, 活跃: 1.2 },
    { t: 0.71, 全身侧翻: 2, 左膝弯: 18, 右膝弯: 0, 头歪: -6 }, { t: 1.43, 全身侧翻: 0, 左膝弯: 0, 右膝弯: 0, 头歪: 0 },
    { t: 2.14, 全身侧翻: -2, 左膝弯: 0, 右膝弯: 18, 头歪: 6 }, { t: 2.86, 全身侧翻: 0, 左膝弯: 0, 右膝弯: 0, 头歪: 0, 活跃: 1.2 } ] },

  // ---- (round 5) poses written from the YSM study's rules: the two sides never the same, the waist and chest tilting
  // against each other (an S), a hand near the face, the head turned + tilted + a little down, weight on one foot
  打招呼: { kind: 'words', len: 2.6, keys: [
    { t: 0, 右肩外: 0, 右肩前: 0, 右肘侧: 0, 左肩前: 0, 左肘弯: 0, 腰转: 0, 头转: 0, 头歪: 0, 重心: 0 },
    { t: 0.5, 右肩外: 140, 右肩前: 10, 右肘侧: 40, 左肩前: 10, 左肘弯: 25, 腰转: -8, 头转: -6, 头歪: -6, 重心: 0.4, 表情: 'smile' },
    { t: 0.8, 右肘侧: 10 }, { t: 1.1, 右肘侧: 40 }, { t: 1.4, 右肘侧: 10 }, { t: 1.7, 右肘侧: 35 },
    { t: 2.0, 右肩外: 140, 右肩前: 10, 腰转: -8, 头转: -6, 头歪: -6, 重心: 0.4 },
    { t: 2.6, 右肩外: 0, 右肩前: 0, 右肘侧: 0, 左肩前: 0, 左肘弯: 0, 腰转: 0, 头转: 0, 头歪: 0, 重心: 0, 表情: 'calm' } ] },
  笑而不语: { kind: 'words', len: 1.2, hold: true, keys: [
    { t: 0, 右手到: '嘴边', 右手到程度: 0, 左手到: '身前', 左手到程度: 0, 头转: 0, 头点: 0, 头歪: 0, 重心: 0, 腰歪: 0, 胸歪: 0 },
    { t: 1.2, 右手到: '嘴边', 右手到程度: 1, 左手到: '身前', 左手到程度: 1, 头转: -15, 头点: 5, 头歪: 6, 重心: 0.5, 腰歪: -3, 胸歪: 3, 表情: 'smile' } ] },
  叉腰: { kind: 'words', len: 1.0, hold: true, keys: [
    { t: 0, 左手到: '左腰', 左手到程度: 0, 右肘弯: 0, 重心: 0, 腰歪: 0, 胸歪: 0, 头歪: 0, 头转: 0 },
    { t: 1.0, 左手到: '左腰', 左手到程度: 1, 右肘弯: 12, 右肩外: 4, 重心: 0.65, 腰歪: 4, 胸歪: -5, 头歪: -7, 头转: 6, 表情: 'smile' } ] },
  出神: { kind: 'words', len: 1.4, hold: true, keys: [
    { t: 0, 左手到: '左脸', 左手到程度: 0, 头点: 0, 头转: 0, 头歪: 0, 重心: 0, 胸歪: 0 },
    { t: 1.4, 左手到: '左脸', 左手到程度: 0.85, 右手到: '身前', 右手到程度: 0.7, 头点: 12, 头转: 18, 头歪: 6, 重心: -0.45, 胸歪: 2, 表情: 'sleepy' } ] },
  摇摇: { kind: 'words', len: 2.0, loop: true, keys: [
    { t: 0, 左手到: '身前', 右手到: '身前', 左手到程度: 1, 右手到程度: 1, 腰歪: 4, 重心: 0.6, 头歪: -4, 表情: 'smile' },
    { t: 1.0, 腰歪: -4, 重心: -0.6, 头歪: 4 },
    { t: 2.0, 腰歪: 4, 重心: 0.6, 头歪: -4 } ] },
  害羞: { kind: 'words', len: 4.0, loop: true, keys: [
    { t: 0, 右手到: '胸前', 右手到程度: 0.9, 左手到: '身前', 左手到程度: 0.8, 头点: 10, 腰转: 6, 腰歪: 4, 重心: 0.4, 头歪: 5, 表情: 'smile' },
    { t: 2.0, 头点: 13, 腰转: -6, 腰歪: -4, 重心: -0.4, 头歪: -3 },
    { t: 4.0, 头点: 10, 腰转: 6, 腰歪: 4, 重心: 0.4, 头歪: 5 } ] },
  晃晃: { kind: 'words', len: 2.1, loop: true, keys: [
    { t: 0, 胸歪: 10, 头歪: 12, 左肩外: 5, 右肩外: -5, 表情: 'smile' },
    { t: 1.05, 胸歪: -10, 头歪: -12, 左肩外: -5, 右肩外: 5 },
    { t: 2.1, 胸歪: 10, 头歪: 12, 左肩外: 5, 右肩外: -5 } ] },

  // ---- (12-19) the three small greetings, written in joint words in place of the motion capture ones (CC BY-NC, taken
  // out); arms and head only, so she can do them standing or walking
  女挥手: { kind: 'words', len: 2.4, keys: [
    { t: 0, 右肩外: 0, 右肩前: 0, 右肘侧: 0, 头歪: 0 },
    { t: 0.45, 右肩外: 40, 右肩前: 20, 右肘侧: 125, 头歪: 5, 表情: 'smile' },
    { t: 0.7, 右肘侧: 108 }, { t: 0.95, 右肘侧: 132 }, { t: 1.2, 右肘侧: 108 }, { t: 1.45, 右肘侧: 132 }, { t: 1.7, 右肘侧: 120 },
    { t: 1.9, 右肩外: 40, 右肩前: 20, 头歪: 5 },
    { t: 2.4, 右肩外: 0, 右肩前: 0, 右肘侧: 0, 头歪: 0, 表情: 'calm' } ] },
  女举手: { kind: 'words', len: 2.2, keys: [
    { t: 0, 右肩外: 0, 右肩前: 0, 右肘侧: 0, 头点: 0, 头歪: 0 },
    { t: 0.5, 右肩外: 155, 右肩前: 12, 右肘侧: 12, 头点: -4, 头歪: -4, 表情: 'smile' },
    { t: 1.5, 右肩外: 155, 右肩前: 12, 右肘侧: 12, 头点: -4, 头歪: -4 },
    { t: 2.2, 右肩外: 0, 右肩前: 0, 右肘侧: 0, 头点: 0, 头歪: 0, 表情: 'calm' } ] },
  女双手挥: { kind: 'words', len: 2.4, keys: [
    { t: 0, 左肩前: 0, 右肩前: 0, 左肩外: 0, 右肩外: 0, 左肘弯: 0, 右肘弯: 0, 头歪: 0 },
    { t: 0.4, 左肩前: 35, 右肩前: 35, 左肩外: 14, 右肩外: 14, 左肘弯: 95, 右肘弯: 95, 头歪: 4, 表情: 'smile' },
    { t: 0.65, 左肩外: 24, 右肩外: 6 }, { t: 0.9, 左肩外: 6, 右肩外: 24 }, { t: 1.15, 左肩外: 24, 右肩外: 6 },
    { t: 1.4, 左肩外: 6, 右肩外: 24 }, { t: 1.65, 左肩外: 14, 右肩外: 14 },
    { t: 1.9, 左肩前: 35, 右肩前: 35, 左肘弯: 95, 右肘弯: 95, 头歪: 4 },
    { t: 2.4, 左肩前: 0, 右肩前: 0, 左肩外: 0, 右肩外: 0, 左肘弯: 0, 右肘弯: 0, 头歪: 0, 表情: 'calm' } ] },

  // ---- actions from the motion library
  说话:     { kind: 'lib', clip: 'Idle_Talking_Loop', loop: true, mask: 'upper' },
  跪着修东西: { kind: 'lib', clip: 'Fixing_Kneeling', loop: false },
  // (11-05, user: sitting -- "legs together, turned to one side, both hands on her knees; later we'll see what the hands
  //  hold"). Written in joint words: she comes down (下沉) to chair height, knees together, her lower legs swept to
  //  her right, her hands resting on her knees. No chair yet, so she sits in the air; held until another motion,
  //  then played back to stand up.)
  // (11-05: on a chair -- 坐到: '椅子' brings her hips onto its seat; chair: true asks for one. With none she sits in the air.)
  坐下: { kind: 'words', len: 2.4, hold: true, skirtFree: true, chair: true, keys: [   // (2.4 s: user, 'too fast')
    { t: 0, 下沉: 0, 坐到: '椅子', 坐到程度: 0, 左腿前: 0, 右腿前: 0, 左膝弯: 0, 右膝弯: 0, 左腿外: 0, 右腿外: 0, 左腿扭: 0, 右腿扭: 0, 弯腰: 0, 挺胸: 0, 头歪: 0,
      左手到: '左膝', 右手到: '右膝', 左手到程度: 0, 右手到程度: 0 },
    { t: 1.0, 下沉: 0.15, 坐到程度: 0.35, 左腿前: 40, 右腿前: 40, 左膝弯: 45, 右膝弯: 45, 弯腰: 14, 左手到程度: 0.4, 右手到程度: 0.4 },
    { t: 2.4, 下沉: 0.42, 坐到程度: 1, 左腿前: 84, 右腿前: 95, 左膝弯: 100, 右膝弯: 108, 左腿外: -12, 右腿外: -15, 左腿扭: -28, 右腿扭: 28,
      弯腰: 0, 挺胸: 3, 头歪: 4, 头点: 4, 左手到程度: 1, 右手到程度: 1, 表情: 'smile' } ] },   // (the picture: '斜放式' -- upright, knees together, both shins slanted the same way, feet together)
  // (2026-11-07, user: "the lounger can't be lain on yet") lying back on a lounger: sit on its side edge (to 2.4 s), then
  // lean back along its raised back with the legs straight out on the cushion. The turn from the side onto the lounger is
  // the caller's (it follows this motion's own clock), so the same motion played back gets her up the same way.
  // 全身前后 -30 tips the legs up too; 腿前 60 brings them back level. Not in GROUPS: no lounger finder for members yet.
  躺下: { kind: 'words', len: 4.2, hold: true, skirtFree: true, chair: true, lie: true, keys: [
    { t: 0, 下沉: 0, 坐到: '椅子', 坐到程度: 0, 全身前后: 0, 左腿前: 0, 右腿前: 0, 左膝弯: 0, 右膝弯: 0, 左腿外: 0, 右腿外: 0, 弯腰: 0, 头点: 0,
      左肩前: 0, 右肩前: 0, 左肘弯: 0, 右肘弯: 0, 左手到: '左膝', 右手到: '右膝', 左手到程度: 0, 右手到程度: 0 },
    { t: 1.0, 下沉: 0.15, 坐到程度: 0.35, 左腿前: 40, 右腿前: 40, 左膝弯: 45, 右膝弯: 45, 弯腰: 14, 左手到程度: 0.4, 右手到程度: 0.4 },
    { t: 2.4, 下沉: 0.42, 坐到程度: 1, 全身前后: 0, 左腿前: 88, 右腿前: 88, 左膝弯: 100, 右膝弯: 100, 弯腰: 4, 头点: 0, 左手到程度: 0.8, 右手到程度: 0.8 },
    { t: 4.2, 全身前后: -30, 左腿前: 60, 右腿前: 60, 左膝弯: 6, 右膝弯: 6, 左腿外: 2, 右腿外: 2, 弯腰: 0, 头点: 18,
      左肩前: 12, 右肩前: 12, 左肘弯: 25, 右肘弯: 25, 左手到程度: 0, 右手到程度: 0, 表情: 'smile' } ] },

  // ---- (11-05, the sofa) sitting on a sofa, side by side: knees together and straight ahead -- slanted to one side they
  // would go into the next one's -- leaning back a little, hands on her knees. A sofa is lower and deeper than a chair.
  坐沙发: { kind: 'words', len: 2.4, hold: true, skirtFree: true, chair: true, sofa: true, keys: [
    { t: 0, 下沉: 0, 坐到: '椅子', 坐到程度: 0, 脚着地: 0, 尾巴侧: 0, 尾巴绕: 0, 左腿前: 0, 右腿前: 0, 左膝弯: 0, 右膝弯: 0, 左腿外: 0, 右腿外: 0, 左腿扭: 0, 右腿扭: 0, 弯腰: 0, 挺胸: 0, 头歪: 0,
      左手到: '左膝', 右手到: '右膝', 左手到程度: 0, 右手到程度: 0 },
    { t: 1.0, 下沉: 0.18, 坐到程度: 0.35, 脚着地: 0.4, 左腿前: 40, 右腿前: 40, 左膝弯: 45, 右膝弯: 45, 弯腰: 14, 左手到程度: 0.4, 右手到程度: 0.4 },
    // (round 2: measured, her hips stayed ~6 above the seat -- the set leg angles put her feet through the floor and the
    //  floor check lifted her. 脚着地 lets the legs bend to fit: feet flat on the floor in front, hips on the seat.)
    // (round 3, user: the tail is hard -- "or, sitting down, curl it round to her front": out at her right side, then
    //  curling forward, its tip by her right foot)
    { t: 2.4, 下沉: 0.5, 坐到程度: 1, 脚着地: 1, 尾巴侧: 85, 尾巴绕: 165, 左腿前: 80, 右腿前: 80, 左膝弯: 92, 右膝弯: 92, 左腿外: -3, 右腿外: -3,
      弯腰: -6, 挺胸: 2, 头歪: 3, 头点: 2, 左手到程度: 1, 右手到程度: 1, 表情: 'smile' } ] },

  // ---- (11-05, user: "a book -- read it walking, sitting, lying down, with a page-turning motion; and later there will be a
  // real book for the AIs to read") book: 'hold' asks for a book held in front of her chest, 'floor' for one lying open on
  // the floor in front of her chin. Her hands go to its edges (书左 / 书右); while she reads, the book turns a page now and
  // then and her right hand follows the page's edge over. Only the upper body is written in 看书, so she can read standing
  // or walking.
  // (11-05: on the hands' layer -- she can read standing, walking, or sitting on the sofa, and go on reading as that changes)
  看书: { kind: 'words', len: 1.0, hold: true, book: 'hold', layer: 'up', keys: [
    { t: 0, 左手到: '书左', 右手到: '书右', 左手到程度: 0, 右手到程度: 0, 头点: 0 },
    { t: 1.0, 左手到程度: 1, 右手到程度: 1, 头点: 16, 表情: 'calm' } ] },
  坐着看书: { kind: 'words', len: 2.4, hold: true, skirtFree: true, chair: true, book: 'hold', keys: [
    { t: 0, 下沉: 0, 坐到: '椅子', 坐到程度: 0, 左腿前: 0, 右腿前: 0, 左膝弯: 0, 右膝弯: 0, 左腿外: 0, 右腿外: 0, 左腿扭: 0, 右腿扭: 0, 弯腰: 0, 挺胸: 0, 头歪: 0, 头点: 0,
      左手到: '书左', 右手到: '书右', 左手到程度: 0, 右手到程度: 0 },
    { t: 1.0, 下沉: 0.15, 坐到程度: 0.35, 左腿前: 40, 右腿前: 40, 左膝弯: 45, 右膝弯: 45, 弯腰: 14, 左手到程度: 0.3, 右手到程度: 0.3 },
    { t: 2.4, 下沉: 0.42, 坐到程度: 1, 左腿前: 84, 右腿前: 95, 左膝弯: 100, 右膝弯: 108, 左腿外: -12, 右腿外: -15, 左腿扭: -28, 右腿扭: 28,
      弯腰: 0, 挺胸: 2, 头歪: 3, 头点: 18, 左手到程度: 1, 右手到程度: 1, 表情: 'calm' } ] },
  趴着看书: { kind: 'words', len: 2.8, hold: true, skirtFree: true, book: 'floor', keys: [
    { t: 0, 全身前后: 0, 左腿前: 0, 右腿前: 0, 左膝弯: 0, 右膝弯: 0, 弯腰: 0, 头点: 0, 左手到: '书左', 右手到: '书右', 左手到程度: 0, 右手到程度: 0, 下沉: 0 },
    { t: 0.7, 左腿前: 45, 右腿前: 45, 左膝弯: 90, 右膝弯: 90, 弯腰: 25, 下沉: 0.3 },
    { t: 1.5, 全身前后: 45, 左腿前: 30, 右腿前: 30, 左膝弯: 95, 右膝弯: 95, 弯腰: 20, 头点: -20, 左肩前: 60, 右肩前: 60, 下沉: 0.6 },
    { t: 2.8, 全身前后: 86, 左腿前: 0, 右腿前: 0, 左腿外: 3, 右腿外: 3, 左膝弯: 0, 右膝弯: 0, 弯腰: 0, 头点: -30, 左手到程度: 1, 右手到程度: 1, 下沉: 0.9 } ] },   // (head raised a little less: the book is further out)
  // ---- (11-05, user: "a thing in her hand -- this book -- has to be fetched from a table or a shelf, and after that it stays
  // in her hand") the page walks her to the book and back; these are only the hand: the right hand goes out to the book's
  // handle (物件 -- where the page says it is), and at 0.85 s, the hand there, the book changes hands.
  // ---- (11-05, two together) holding hands: her hand goes to where the two hands meet (对方 -- the page says where, for
  // this pair) and stays; only the arm is written, so the two can stand or walk like that. 牵手 is the right hand (she
  // who asked, on the other's left), 牵手左 the left (the one asked).
  // (11-05, user: "the upper body and the lower body are two" -- these are on the hands' layer (layer: 'up'): the two can
  //  stand, walk or sit while holding hands, and the hands stay held while that changes)
  牵手: { kind: 'words', len: 1.0, hold: true, layer: 'up', keys: [
    { t: 0, 右手到: '对方', 右手到程度: 0 },
    { t: 1.0, 右手到程度: 1, 表情: 'smile' } ] },
  牵手左: { kind: 'words', len: 1.0, hold: true, layer: 'up', keys: [
    { t: 0, 左手到: '对方', 左手到程度: 0 },
    { t: 1.0, 左手到程度: 1, 表情: 'smile' } ] },

  // (the hug: both hands to the other's back, round her sides -- where exactly, the page says (对方) -- a little nod, a
  //  smile; slower than a hand, arms opening round someone take a moment)
  拥抱: { kind: 'words', len: 1.4, hold: true, layer: 'up', keys: [
    // (round 2, user: "too close -- you could kiss": the heads turn aside -- both to their own left, so face to face they
    //  go past each other, each chin by the other's shoulder -- and tilt a little that way; only a slight nod)
    { t: 0, 左手到: '对方', 右手到: '对方', 左手到程度: 0, 右手到程度: 0, 头点: 0, 头转: 0, 头歪: 0 },
    { t: 1.4, 左手到程度: 1, 右手到程度: 1, 头点: 4, 头转: 28, 头歪: 8, 表情: 'smile' } ] },

  // (the kiss -- user: the first, too-close hug "like a kiss, keep it too": arms round each other as in the hug, but
  //  close (the page stands them 7 apart), the faces toward each other, heads tipped a little to one side so they don't
  //  meet nose to nose, a shy face)
  亲吻: { kind: 'words', len: 1.6, hold: true, layer: 'up', keys: [
    { t: 0, 左手到: '对方', 右手到: '对方', 左手到程度: 0, 右手到程度: 0, 头点: 0, 头歪: 0 },
    { t: 1.6, 左手到程度: 1, 右手到程度: 1, 头点: 8, 头歪: 12, 表情: 'shy' } ] },

  // (from behind -- user: "and a hug from behind": she who comes up behind puts both hands round the other's waist in
  //  front, her head turned to look past the other's shoulder; the one held lays her hands on those arms and leans her
  //  head back a little toward her)
  后背抱: { kind: 'words', len: 1.5, hold: true, layer: 'up', keys: [
    { t: 0, 左手到: '对方', 右手到: '对方', 左手到程度: 0, 右手到程度: 0, 头点: 0, 头转: 0, 头歪: 0 },
    { t: 1.5, 左手到程度: 1, 右手到程度: 1, 头点: 6, 头转: 22, 头歪: 10, 表情: 'smile' } ] },
  被后背抱: { kind: 'words', len: 1.5, hold: true, layer: 'up', keys: [
    { t: 0, 左手到: '对方', 右手到: '对方', 左手到程度: 0, 右手到程度: 0, 头点: 0, 头歪: 0 },
    { t: 0.6, 左手到程度: 0 },
    { t: 1.5, 左手到程度: 1, 右手到程度: 1, 头点: -6, 头歪: -8, 表情: 'shy' } ] },

  // (the princess carry -- user: "a princess carry". She who carries: her left arm under the other's back, her right
  //  under her knees (the page says where, 对方), looking down at her. The one carried: lying back across those arms --
  //  her whole body turned back to lying, her thighs a little up and her knees hanging -- her right arm round the other's
  //  neck, her left hand in her lap, looking up at her, shy. The page lifts her and holds her there.)
  公主抱: { kind: 'words', len: 1.3, hold: true, layer: 'up', keys: [
    { t: 0, 左手到: '对方', 右手到: '对方', 左手到程度: 0, 右手到程度: 0, 头点: 0 },
    { t: 1.0, 左手到程度: 1, 右手到程度: 1 },
    { t: 1.3, 头点: 14, 表情: 'smile' } ] },
  被公主抱: { kind: 'words', len: 1.3, hold: true, skirtFree: true, keys: [
    { t: 0, 全身前后: 0, 腿前: 0, 膝弯: 0, 左腿前: 0, 右腿前: 0, 左膝弯: 0, 右膝弯: 0, 右手到: '对方', 右手到程度: 0, 左手到: '身前', 左手到程度: 0, 头点: 0 },
    { t: 1.3, 全身前后: -78, 左腿前: 32, 右腿前: 28, 左膝弯: 80, 右膝弯: 85, 右手到程度: 1, 左手到程度: 0.8, 头点: 18, 表情: 'shy' } ] },
  // (round the waist and spin -- user: "from the front, hold her round the waist and spin": she who spins her holds her
  //  waist, looking up at her, laughing; the one spun has her hands on the other's shoulders, her lower legs kicked up
  //  behind, laughing, looking down. The page lifts her a little and turns the two round their middle.)
  抱腰转: { kind: 'words', len: 0.8, hold: true, layer: 'up', keys: [
    { t: 0, 左手到: '对方', 右手到: '对方', 左手到程度: 0, 右手到程度: 0, 头点: 0 },
    { t: 0.8, 左手到程度: 1, 右手到程度: 1, 头点: -10, 表情: 'laugh' } ] },
  被抱转: { kind: 'words', len: 0.8, hold: true, skirtFree: true, keys: [
    { t: 0, 左手到: '对方', 右手到: '对方', 左手到程度: 0, 右手到程度: 0, 左膝弯: 0, 右膝弯: 0, 头点: 0 },
    { t: 0.8, 左手到程度: 1, 右手到程度: 1, 左膝弯: 55, 右膝弯: 70, 头点: 12, 表情: 'laugh' } ] },

  // ---- (11-05, the vase: "walk to the vase, bend, put a flower in") the page walks her to the table; this is the hand: out
  // to the bucket (物件 -- the page says where; at 0.85 s she has the flower), then over to the vase's mouth (by 2.05 s it is
  // in), a little bow over the table, a smile. 插花左 is the same with her left hand, for when her right holds a book.
  插花: { kind: 'words', len: 2.9, fetch: 'flower', keys: [
    { t: 0, 右手到: '物件', 右手到程度: 0, 弯腰: 0, 头点: 0 },
    { t: 0.85, 右手到程度: 1, 弯腰: 12, 头点: 14 },
    { t: 1.0, 右手到程度: 1 },
    { t: 1.45, 右手到程度: 0.85, 弯腰: 8 },
    { t: 2.05, 右手到程度: 1, 弯腰: 6, 头点: 12, 表情: 'smile' },
    { t: 2.2, 右手到程度: 1 },
    { t: 2.9, 右手到程度: 0, 弯腰: 0, 头点: 0 } ] },
  插花左: { kind: 'words', len: 2.9, fetch: 'flowerL', keys: [
    { t: 0, 左手到: '物件', 左手到程度: 0, 弯腰: 0, 头点: 0 },
    { t: 0.85, 左手到程度: 1, 弯腰: 12, 头点: 14 },
    { t: 1.0, 左手到程度: 1 },
    { t: 1.45, 左手到程度: 0.85, 弯腰: 8 },
    { t: 2.05, 左手到程度: 1, 弯腰: 6, 头点: 12, 表情: 'smile' },
    { t: 2.2, 左手到程度: 1 },
    { t: 2.9, 左手到程度: 0, 弯腰: 0, 头点: 0 } ] },
  拿书: { kind: 'words', len: 1.8, fetch: 'take', keys: [
    { t: 0, 右手到: '物件', 右手到程度: 0, 弯腰: 0, 头点: 0 },
    { t: 0.85, 右手到程度: 1, 弯腰: 6, 头点: 8, 表情: 'smile' },
    { t: 1.05, 右手到程度: 1 },
    { t: 1.8, 右手到程度: 0, 弯腰: 0, 头点: 0 } ] },
  放回书: { kind: 'words', len: 1.8, fetch: 'put', keys: [
    { t: 0, 右手到: '物件', 右手到程度: 0, 弯腰: 0, 头点: 0 },
    { t: 0.85, 右手到程度: 1, 弯腰: 6, 头点: 8 },
    { t: 1.05, 右手到程度: 1 },
    { t: 1.8, 右手到程度: 0, 弯腰: 0, 头点: 0, 表情: 'calm' } ] },
};

// ---- (user: "so many buttons, I can't tell what is from when") how the test page groups them, and where each comes from.
// 来源: v2.7 = the first motions she passed (hand-written); 新写 = written later from the YSM / MMD notes; 动作库 = Quaternius
// (CC0); 对比 = kept only to compare. (The 动捕 ones -- Bandai Namco Research, CC BY-NC 4.0 -- were taken out 12-19.)
export const GROUPS = {
  // (11-05, user crossed out: 优雅站, 走路, both runs, 蹲着走, 鞠躬, 跳舞 and the whole 其他 row -- taken out of the library)
  底层: [
    ['站着', ['待机']],
    ['走', ['女走', '女走B']],
    ['蹲', ['蹲着']],
    ['对比用', ['旧版走路', '原样走'], true],
  ],
  动作: [
    ['打招呼', ['女挥手', '女双手挥', '女举手', '打招呼', '挥手']],
    ['头', ['点头', '摇头']],
    ['少女姿势', ['笑而不语', '叉腰', '出神', '摇摇', '害羞', '晃晃', '托腮']],
    ['全身', ['拍手', '转圈', '伸懒腰', '晃来晃去', '张望', '说话']],
    ['坐、趴、跪', ['坐下', '坐沙发', '趴地上', '跪着修东西']],
    ['书', ['拿书', '看书', '坐着看书', '趴着看书', '放回书']],
    ['花瓶', ['插花']],
  ],
};
export const NOTES = {
  看书: '新写 · 11-05 · 书捧在胸前，只用上半身，可以边走边看；手上没书会先去拿', 坐着看书: '新写 · 走到椅子前坐下看', 趴着看书: '新写 · 书放在头前面的地上',
  插花: '新写 · 11-05 · 走到桌前，从花桶里拿一枝花插进花瓶；两个位置，人多了排队轮流',
  坐沙发: '新写 · 11-05 · 走到沙发上离自己最近的空位坐下，可以几个人并排坐；没空位就坐椅子',
  拿书: '新写 · 11-05 · 走到书架或桌子前，右手拿一本书，之后一直拿在手上', 放回书: '新写 · 把手上的书放回它原来的地方',
  待机: '新写 · 11-05 · 重心压一脚、放松的脚踮起，隔一阵出神再换脚（YSM、MMD 笔记）；做动作时这些小动作停下',
  女走: '动作库 · 正式走路 · 放慢到 0.46 倍（12-19 换下动捕）', 女走B: '动作库 · 普通走路 · 放慢到 0.46 倍（12-19 换下动捕）',
  蹲着: '动作库',
  旧版走路: '对比 · v2.7 的做法搬到新身体', 原样走: '对比 · 动作库原样',
  女挥手: '新写 · 12-19 · 手抬到肩旁小小地摇', 女双手挥: '新写 · 12-19 · 两手在胸前摇', 女举手: '新写 · 12-19 · 举起右手',
  打招呼: '新写 · 照 YSM 笔记', 挥手: 'v2.7',
  点头: 'v2.7', 摇头: 'v2.7',
  笑而不语: '新写 · 一手捂嘴、一手横在身前', 叉腰: '新写', 出神: '新写 · 手到脸边、头转开', 摇摇: '新写 · 两手在小腹前、左右摇',
  害羞: '新写 · 手放胸口', 晃晃: '新写 · 胸和头左右歪', 托腮: 'v2.7',
  拍手: 'v2.7', 转圈: 'v2.7', 伸懒腰: 'v2.7（原来是程序，改写成关节词）· 11-05 收小', 晃来晃去: 'v2.7（同上）', 张望: 'v2.7（同上）',
  说话: '动作库 · 只用上半身',
  坐下: '新写 · 11-05 · 并腿斜向一边、双手放膝盖；还没有椅子，会坐在空中', 趴地上: 'v2.7', 跪着修东西: '动作库',
};
