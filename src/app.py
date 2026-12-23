import streamlit as st
import sys
import os

# プロジェクトのルートディレクトリをモジュール検索パスに追加
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from components.pages import home, analytics, assistant, assistant_demo, demand_forecast


def _show_demo() -> bool:
    """開発用のデモ画面（中の判断の仕組みが見える）は、ASSISTANT_DEMO=1 のときだけメニューに出す。"""
    from src.components.assistant.fallback import c

    c.load_env()
    flag = os.environ.get("ASSISTANT_DEMO", "")
    if not flag:
        try:
            flag = str(st.secrets.get("ASSISTANT_DEMO", ""))
        except Exception:
            flag = ""
    return flag == "1"


# サイドバーにページ選択メニューを作成
st.sidebar.title("ナビゲーション")
page = st.sidebar.radio(
    label="ページを選択",
    options=[
        "ホーム",
        "麺の需要予測",
        "日報分析",
        "時間別分析",
        "月別分析",
        "曜日別分析",
        "ラーメン",
        "ランチ分析",
        "アルコール",
        "年間分析",
        "AIに質問する",
    ] + (["AIに聞く（デモ）"] if _show_demo() else [])
)

# 選択に応じて該当ページを表示
if page == "ホーム":
    st.title("みつか坊主 - ホーム")
    home.show()

elif page == "麺の需要予測":
    st.title("みつか坊主 - 麺の需要予測")
    demand_forecast.show()

elif page == "日報分析":
    st.title("みつか坊主 - 日別分析")
    analytics.daily_report_analysis()

elif page == "時間別分析":
    st.title("みつか坊主 - 時間別分析")
    analytics.hourly_report_analysis()

elif page == "月別分析":
    st.title("みつか坊主 - 月別分析")
    analytics.monthly_report_analysis()

elif page == "年間分析":
    st.title("みつか坊主 - 年間分析")
    analytics.yearly_report_analysis()

elif page == "曜日別分析":
    st.title("みつか坊主 - 曜日別分析")
    analytics.weekly_report_analysis()

elif page == "ラーメン":
    st.title("みつか坊主 - ラーメン")
    analytics.ramen_analysis()

elif page == "ランチ分析":
    st.title("みつか坊主 - ランチ")
    analytics.lunch_ramen_analysis()

elif page == "アルコール":
    st.title("みつか坊主 - アルコール")
    analytics.alchohol_analysis()

elif page == "AIに質問する":
    st.title("みつか坊主 - AIに質問する")
    assistant.show()

elif page == "AIに聞く（デモ）":
    st.title("みつか坊主 - AIに聞く（デモ）")
    assistant_demo.show()
