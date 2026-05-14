from novel_forge_server.ai_tells import ai_tell_messages, analyze_ai_tells


def codes(findings):
    return {item["code"] for item in findings}


def test_ai_tells_detects_structural_patterns():
    text = "\n\n".join(
        [
            "沈照似乎听见风声。沈照似乎没有回头。沈照似乎握紧玄铁令。然而墙缝里的光仍在抖。",
            "沈照似乎听见脚步。沈照似乎没有说话。沈照似乎看向旧伤。然而空气仿佛凝固。",
            "沈照似乎听见低语。沈照似乎停住呼吸。沈照似乎靠近暗门。然而空气仿佛凝固。",
            "沈照似乎听见笑声。沈照似乎抬起秘火。沈照似乎终于明白。然而空气仿佛凝固。",
        ]
    )

    result = analyze_ai_tells(text)

    assert "ai_tell_paragraph_uniformity" in codes(result)
    assert "ai_tell_hedge_density" in codes(result)
    assert "ai_tell_formulaic_transitions" in codes(result)
    assert "ai_tell_same_prefix_sentences" in codes(result)
    assert "ai_tell_fatigue_words" in codes(result)
    assert all(item["severity"] in {"warning", "info"} for item in result)
    assert any("AI 腔检测" in message for message in ai_tell_messages(result))


def test_ai_tells_keeps_normal_prose_quiet():
    text = (
        "沈照把玄铁令贴近墙缝，火光先是一暗，随后沿着石纹钻了进去。\n\n"
        "顾砚没有催他，只把灯罩压低。巷口传来更夫的梆子声，第三下落完，墙后响起锁簧松开的轻响。\n\n"
        "暗门只开了一线，冷水味从里面涌出。沈照看见台阶尽头有半枚被烧黑的家印，指腹下意识收紧。"
    )

    assert analyze_ai_tells(text) == []
