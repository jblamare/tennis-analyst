"""Offline unit tests for ingestion helpers and DuckDB pipeline."""

from __future__ import annotations

from pathlib import Path

import duckdb

from tennis_analyst.ingest.pipeline import build_database, clean_col_name, stats_table_name


def test_clean_col_name() -> None:
    assert clean_col_name("Player 1") == "player_1"
    assert clean_col_name("Final TB?") == "final_tb"
    assert clean_col_name("Gm#") == "gm_num"
    assert clean_col_name("1st") == "first_serve"
    assert clean_col_name("2nd") == "second_serve"
    assert clean_col_name("PtWinner") == "pt_winner"
    assert clean_col_name("ServeDirection") == "serve_direction"


def test_stats_table_name() -> None:
    assert stats_table_name("charting-m-stats-ServeDirection.csv") == "mcp_stats_serve_direction"
    assert stats_table_name("charting-w-stats-ServeDirection.csv") == "mcp_stats_serve_direction"
    assert stats_table_name("charting-m-stats-SnV.csv") == "mcp_stats_snv"
    assert stats_table_name("charting-w-stats-KeyPointsReturn.csv") == "mcp_stats_key_points_return"


def test_build_database_dedup_empty_ongoing_and_year_filter(tmp_path: Path) -> None:
    tml_dir = tmp_path / "raw" / "tml"
    mcp_dir = tmp_path / "raw" / "mcp"
    tml_dir.mkdir(parents=True)
    mcp_dir.mkdir(parents=True)

    (tml_dir / "ATP_Database.csv").write_text(
        "id,player,atpname,birthdate,weight,height,turnedpro,birthplace,coaches,hand,backhand,ioc\n"
        "A0E2,Carlos Alcaraz,Carlos Alcaraz,20030505,74,183,2018,El Palmar,Juan Carlos Ferrero,R,2H,ESP\n"
        "S0AG,Jannik Sinner,Jannik Sinner,20010816,77,191,2018,Innichen,Simone Vagnozzi,R,2H,ITA\n",
        encoding="utf-8",
    )

    tml_header = (
        "tourney_id,tourney_name,surface,draw_size,tourney_level,indoor,tourney_date,match_num,"
        "winner_id,winner_seed,winner_entry,winner_name,winner_hand,winner_ht,winner_ioc,winner_age,"
        "winner_rank,winner_rank_points,loser_id,loser_seed,loser_entry,loser_name,loser_hand,"
        "loser_ht,loser_ioc,loser_age,loser_rank,loser_rank_points,score,best_of,round,minutes,"
        "w_ace,w_df,w_svpt,w_1stIn,w_1stWon,w_2ndWon,w_SvGms,w_bpSaved,w_bpFaced,"
        "l_ace,l_df,l_svpt,l_1stIn,l_1stWon,l_2ndWon,l_SvGms,l_bpSaved,l_bpFaced"
    )
    (tml_dir / "2024.csv").write_text(
        f"{tml_header}\n"
        "2024-520,Roland Garros,Clay,128,G,O,20240527,100,A0E2,3,,Carlos Alcaraz,R,183,ESP,21.0,3,7300,S0AG,2,,Jannik Sinner,R,191,ITA,22.7,2,8770,2-6 6-3 3-6 6-4 6-3,5,SF,249,3,3,150,90,60,30,24,5,10,8,4,155,95,62,28,24,6,11\n",
        encoding="utf-8",
    )
    (tml_dir / "2025.csv").write_text(f"{tml_header}\n", encoding="utf-8")
    # Ongoing file contains a duplicate of the finalized 2024 match (should dedup) + a new 2025 row.
    (tml_dir / "ongoing_tourneys.csv").write_text(
        f"{tml_header}\n"
        "2024-520,Roland Garros,Clay,128,G,O,20240527,100,A0E2,3,,Carlos Alcaraz,R,183,ESP,21.0,3,7300,S0AG,2,,Jannik Sinner,R,191,ITA,22.7,2,8770,2-6 6-3 3-6 6-4 6-3,5,SF,249,3,3,150,90,60,30,24,5,10,8,4,155,95,62,28,24,6,11\n"
        "2025-580,Australian Open,Hard,128,G,O,20250113,10,S0AG,1,,Jannik Sinner,R,191,ITA,23.4,1,11830,A0E2,3,,Carlos Alcaraz,R,183,ESP,21.6,3,7010,6-4 6-4 6-4,5,F,150,10,1,90,60,48,18,15,2,2,4,2,95,58,38,16,15,4,7\n",
        encoding="utf-8",
    )

    (mcp_dir / "charting-m-matches.csv").write_text(
        "match_id,Player 1,Player 2,Pl 1 hand,Pl 2 hand,Date,Tournament,Round,Time,Court,Surface,Umpire,Best of,Final TB?,Charted by\n"
        "20230716-M-Wimbledon-F-Carlos_Alcaraz-Jannik_Sinner,Carlos Alcaraz,Jannik Sinner,R,R,20230716,Wimbledon,F,14:00,CC,Grass,Ump,5,1,Alice\n"
        "20240607-M-Roland_Garros-SF-Carlos_Alcaraz-Jannik_Sinner,Carlos Alcaraz,Jannik Sinner,R,R,20240607,Roland Garros,SF,14:30,PC,Clay,Ump,5,1,Bob\n",
        encoding="utf-8",
    )
    (mcp_dir / "charting-m-points-2020s.csv").write_text(
        "match_id,Pt,Set1,Set2,Gm1,Gm2,Pts,Gm#,TbSet,Svr,1st,2nd,Notes,PtWinner\n"
        "20230716-M-Wimbledon-F-Carlos_Alcaraz-Jannik_Sinner,1,0,0,0,0,0-0,1,True,1,4*,,,1\n"
        "20240607-M-Roland_Garros-SF-Carlos_Alcaraz-Jannik_Sinner,1,0,0,0,0,0-0,1,True,1,6w,5b3n@,test,1\n",
        encoding="utf-8",
    )
    (mcp_dir / "charting-m-stats-ServeDirection.csv").write_text(
        "match_id,player,row,deuce_wide,deuce_middle,deuce_t,ad_wide,ad_middle,ad_t\n"
        "20230716-M-Wimbledon-F-Carlos_Alcaraz-Jannik_Sinner,Carlos Alcaraz,Total,10,5,10,8,4,12\n"
        "20240607-M-Roland_Garros-SF-Carlos_Alcaraz-Jannik_Sinner,Carlos Alcaraz,Total,14,15,16,8,5,26\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "data" / "tennis.duckdb"
    counts = build_database(tmp_path / "raw", db_path, years=[2024, 2025], tours=["ATP"])

    assert counts["tml_players"] == 2
    assert counts["tml_matches"] == 2  # duplicate 2024 row dropped, 2025 ongoing kept
    assert counts["mcp_matches"] == 1  # 2023 filtered out
    assert counts["mcp_points"] == 1
    assert counts["mcp_stats_serve_direction"] == 1
    assert counts["player_resolution"] == 2

    with duckdb.connect(str(db_path), read_only=True) as conn:
        cols = [
            r[0]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'mcp_points' ORDER BY ordinal_position"
            ).fetchall()
        ]
        assert "first_serve" in cols
        assert "second_serve" in cols
        assert "gm_num" in cols
        assert "pt_winner" in cols
        is_ongoing_2024 = conn.execute(
            "SELECT is_ongoing FROM tml_matches WHERE tourney_id = '2024-520'"
        ).fetchone()[0]
        assert is_ongoing_2024 is False

    # Also verify empty (header-only) ongoing_tourneys.csv works cleanly.
    (tml_dir / "ongoing_tourneys.csv").write_text(tml_header + "\n", encoding="utf-8")
    counts2 = build_database(tmp_path / "raw", db_path, years=[2024], tours=["ATP"])
    assert counts2["tml_matches"] == 1


def test_build_database_repairs_malformed_and_dedups_mcp_matches(tmp_path: Path) -> None:
    tml_dir = tmp_path / "raw" / "tml"
    mcp_dir = tmp_path / "raw" / "mcp"
    tml_dir.mkdir(parents=True)
    mcp_dir.mkdir(parents=True)

    (tml_dir / "ATP_Database.csv").write_text(
        "id,player,atpname,birthdate,weight,height,turnedpro,birthplace,coaches,hand,backhand,ioc\n"
        "A0E2,Carlos Alcaraz,Carlos Alcaraz,20030505,74,183,2018,El Palmar,,R,2H,ESP\n"
        "S0AG,Jannik Sinner,Jannik Sinner,20010816,77,191,2018,Innichen,,R,2H,ITA\n",
        encoding="utf-8",
    )
    tml_header = (
        "tourney_id,tourney_name,surface,draw_size,tourney_level,indoor,tourney_date,match_num,"
        "winner_id,winner_seed,winner_entry,winner_name,winner_hand,winner_ht,winner_ioc,winner_age,"
        "winner_rank,winner_rank_points,loser_id,loser_seed,loser_entry,loser_name,loser_hand,"
        "loser_ht,loser_ioc,loser_age,loser_rank,loser_rank_points,score,best_of,round,minutes,"
        "w_ace,w_df,w_svpt,w_1stIn,w_1stWon,w_2ndWon,w_SvGms,w_bpSaved,w_bpFaced,"
        "l_ace,l_df,l_svpt,l_1stIn,l_1stWon,l_2ndWon,l_SvGms,l_bpSaved,l_bpFaced"
    )
    (tml_dir / "2024.csv").write_text(
        f"{tml_header}\n"
        "2024-520,Roland Garros,Clay,128,G,O,20240527,100,A0E2,3,,Carlos Alcaraz,R,183,ESP,21.0,3,7300,S0AG,2,,Jannik Sinner,R,191,ITA,22.7,2,8770,6-4 6-4,3,RR,100,3,3,70,45,30,15,10,2,4,4,2,72,46,31,14,10,3,5\n",
        encoding="utf-8",
    )

    (mcp_dir / "charting-m-matches.csv").write_text(
        "match_id,Player 1,Player 2,Pl 1 hand,Pl 2 hand,Date,Tournament,Round,Time,Court,Surface,Umpire,Best of,Final TB?,Charted by\n"
        # Case B: missing Surface & Charted by (13/15 cols)
        "20240915-M-Davis_Cup_World_Group-RR-Tallon_Griekspoor-Flavio_Cobolli,Tallon Griekspoor,Flavio Cobolli,R,R,20240915,Davis Cup World Group,RR,18:05,Unipol Arena,Eva Asderaki-Moore,3,1\n"
        # Case A: missing Player 1 & Player 2 (13/15 cols), paired with duplicate valid row
        "20240915-M-Davis_Cup_World_Group-RR-Botic_Van_De_Zandschulp-Matteo_Berrettini,R,R,20240915,Davis Cup World Group,RR,15:15,Unipol Arena,Hard,Arnaud Gabas,3,1,Zindaras\n"
        "20240915-M-Davis_Cup_World_Group-RR-Botic_Van_De_Zandschulp-Matteo_Berrettini,Botic Van De Zandschulp,Matteo Berrettini,,,20240915,Davis_Cup_World_Group,RR,,,Hard,,,,Zindaras\n"
        # Physical duplicate under different match_id tournament spelling
        "20240826-M-Winston_Salem-R16-Arthur_Fery-Mees_Rottgering,Arthur Fery,Mees Rottgering,R,R,20240826,Winston Salem,R16,,,Hard,,3,1,Zindaras\n"
        "20240826-M-Winston-Salem-R16-Arthur_Fery-Mees_Rottgering,Arthur Fery,Mees Rottgering,R,R,20240826,Winston-Salem,R16,,,Hard,,3,1,Zindaras\n",
        encoding="utf-8",
    )
    (mcp_dir / "charting-m-points-2020s.csv").write_text(
        "match_id,Pt,Set1,Set2,Gm1,Gm2,Pts,Gm#,TbSet,Svr,1st,2nd,Notes,PtWinner\n"
        "20240915-M-Davis_Cup_World_Group-RR-Tallon_Griekspoor-Flavio_Cobolli,1,0,0,0,0,0-0,1,True,1,6w,,,1\n"
        "20240826-M-Winston_Salem-R16-Arthur_Fery-Mees_Rottgering,1,0,0,0,0,0-0,1,True,1,4*,,,1\n"
        "20240826-M-Winston-Salem-R16-Arthur_Fery-Mees_Rottgering,1,0,0,0,0,0-0,1,True,1,4*,,,1\n",
        encoding="utf-8",
    )
    (mcp_dir / "charting-m-stats-ServeDirection.csv").write_text(
        "match_id,player,row,deuce_wide,deuce_middle,deuce_t,ad_wide,ad_middle,ad_t\n"
        "20240826-M-Winston_Salem-R16-Arthur_Fery-Mees_Rottgering,Arthur Fery,Total,1,2,3,4,5,6\n"
        "20240826-M-Winston-Salem-R16-Arthur_Fery-Mees_Rottgering,Arthur Fery,Total,1,2,3,4,5,6\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "data" / "tennis.duckdb"
    counts = build_database(tmp_path / "raw", db_path, years=[2024], tours=["ATP"])
    assert counts["mcp_matches"] == 3  # Griekspoor, Berrettini (coalesced), Fery (deduped)
    assert counts["mcp_points"] == 2  # Griekspoor kept, duplicate Fery copy dropped
    assert counts["mcp_stats_serve_direction"] == 1

    with duckdb.connect(str(db_path), read_only=True) as conn:
        griek = conn.execute(
            "SELECT surface, umpire, best_of, charted_by FROM mcp_matches WHERE player_1 = 'Tallon Griekspoor'"
        ).fetchone()
        assert griek == (None, "Eva Asderaki-Moore", 3, None)

        berr = conn.execute(
            "SELECT player_1, player_2, surface, umpire, best_of FROM mcp_matches WHERE player_1 = 'Botic Van De Zandschulp'"
        ).fetchone()
        assert berr == ("Botic Van De Zandschulp", "Matteo Berrettini", "Hard", "Arnaud Gabas", 3)

        meta = dict(conn.execute("SELECT key, value FROM ingest_metadata").fetchall())
        assert meta["mcp_matches_repaired_rows"] == "2"
        assert meta["mcp_matches_deduped_pairs"] == "2"


def test_build_database_multi_tour_atp_and_wta(tmp_path: Path) -> None:
    tml_dir = tmp_path / "raw" / "tml"
    mcp_dir = tmp_path / "raw" / "mcp"
    tml_dir.mkdir(parents=True)
    mcp_dir.mkdir(parents=True)

    (tml_dir / "ATP_Database.csv").write_text(
        "id,player,atpname,birthdate,weight,height,turnedpro,birthplace,coaches,hand,backhand,ioc\n"
        "A0E2,Carlos Alcaraz,Carlos Alcaraz,20030505,74,183,2018,El Palmar,,R,2H,ESP\n"
        "S0AG,Jannik Sinner,Jannik Sinner,20010816,77,191,2018,Innichen,,R,2H,ITA\n",
        encoding="utf-8",
    )
    tml_header = (
        "tourney_id,tourney_name,surface,draw_size,tourney_level,indoor,tourney_date,match_num,"
        "winner_id,winner_seed,winner_entry,winner_name,winner_hand,winner_ht,winner_ioc,winner_age,"
        "winner_rank,winner_rank_points,loser_id,loser_seed,loser_entry,loser_name,loser_hand,"
        "loser_ht,loser_ioc,loser_age,loser_rank,loser_rank_points,score,best_of,round,minutes,"
        "w_ace,w_df,w_svpt,w_1stIn,w_1stWon,w_2ndWon,w_SvGms,w_bpSaved,w_bpFaced,"
        "l_ace,l_df,l_svpt,l_1stIn,l_1stWon,l_2ndWon,l_SvGms,l_bpSaved,l_bpFaced"
    )
    (tml_dir / "2025.csv").write_text(
        f"{tml_header}\n"
        "2025-520,Roland Garros,Clay,128,G,O,20250525,100,A0E2,2,,Carlos Alcaraz,R,183,ESP,22.0,2,8850,S0AG,1,,Jannik Sinner,R,191,ITA,23.8,1,10880,6-4 6-4 6-4,5,F,160,5,2,90,60,44,18,15,2,4,8,3,92,58,40,16,15,3,6\n",
        encoding="utf-8",
    )
    (tml_dir / "2025_wta.csv").write_text(
        f"{tml_header}\n"
        "2025-520,Roland Garros,Clay,128,G,O,20250525,200,216347,5,,Iga Swiatek,R,176,POL,24.0,5,5500,214544,1,,Aryna Sabalenka,R,182,BLR,27.0,1,10500,6-3 6-3,3,SF,85,2,1,52,36,26,10,9,1,2,4,3,54,32,20,9,9,3,6\n",
        encoding="utf-8",
    )

    mcp_hdr = "match_id,Player 1,Player 2,Pl 1 hand,Pl 2 hand,Date,Tournament,Round,Time,Court,Surface,Umpire,Best of,Final TB?,Charted by"
    (mcp_dir / "charting-m-matches.csv").write_text(
        f"{mcp_hdr}\n"
        "20250608-M-Roland_Garros-F-Carlos_Alcaraz-Jannik_Sinner,Carlos Alcaraz,Jannik Sinner,R,R,20250608,Roland Garros,F,15:00,PC,Clay,Ump,5,1,Alice\n",
        encoding="utf-8",
    )
    (mcp_dir / "charting-w-matches.csv").write_text(
        f"{mcp_hdr}\n"
        "20250605-W-Roland_Garros-SF-Iga_Swiatek-Aryna_Sabalenka,Iga Swiatek,Aryna Sabalenka,R,R,20250605,Roland Garros,SF,15:00,PC,Clay,Ump,3,1,Bob\n",
        encoding="utf-8",
    )

    pts_hdr = "match_id,Pt,Set1,Set2,Gm1,Gm2,Pts,Gm#,TbSet,Svr,1st,2nd,Notes,PtWinner"
    (mcp_dir / "charting-m-points-2020s.csv").write_text(
        f"{pts_hdr}\n"
        "20250608-M-Roland_Garros-F-Carlos_Alcaraz-Jannik_Sinner,1,0,0,0,0,0-0,1,True,1,4*,,,1\n",
        encoding="utf-8",
    )
    (mcp_dir / "charting-w-points-2020s.csv").write_text(
        f"{pts_hdr}\n"
        "20250605-W-Roland_Garros-SF-Iga_Swiatek-Aryna_Sabalenka,1,0,0,0,0,0-0,1,True,1,6w,5b3n@,test,1\n",
        encoding="utf-8",
    )

    stats_hdr = "match_id,player,row,deuce_wide,deuce_middle,deuce_t,ad_wide,ad_middle,ad_t"
    (mcp_dir / "charting-m-stats-ServeDirection.csv").write_text(
        f"{stats_hdr}\n"
        "20250608-M-Roland_Garros-F-Carlos_Alcaraz-Jannik_Sinner,Carlos Alcaraz,Total,1,2,3,4,5,6\n",
        encoding="utf-8",
    )
    (mcp_dir / "charting-w-stats-ServeDirection.csv").write_text(
        f"{stats_hdr}\n"
        "20250605-W-Roland_Garros-SF-Iga_Swiatek-Aryna_Sabalenka,Iga Swiatek,Total,2,3,4,5,6,7\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "data" / "tennis.duckdb"
    counts = build_database(tmp_path / "raw", db_path, years=[2025], tours=["ATP", "WTA"])
    assert counts["tml_matches"] == 2
    assert counts["tml_players"] == 4  # 2 ATP + 2 synthesized WTA
    assert counts["mcp_matches"] == 2
    assert counts["mcp_points"] == 2
    assert counts["mcp_stats_serve_direction"] == 2
    assert counts["player_resolution"] == 4

    with duckdb.connect(str(db_path), read_only=True) as conn:
        tours = dict(conn.execute("SELECT tour, COUNT(*) FROM tml_matches GROUP BY tour").fetchall())
        assert tours == {"ATP": 1, "WTA": 1}
        res_tours = dict(
            conn.execute("SELECT tour, COUNT(*) FROM player_resolution GROUP BY tour").fetchall()
        )
        assert res_tours == {"ATP": 2, "WTA": 2}
        meta = dict(conn.execute("SELECT key, value FROM ingest_metadata").fetchall())
        assert meta["tours"] == "ATP,WTA"


def test_build_database_all_years_and_multi_decade_points(tmp_path: Path) -> None:
    tml_dir = tmp_path / "raw" / "tml"
    mcp_dir = tmp_path / "raw" / "mcp"
    tml_dir.mkdir(parents=True)
    mcp_dir.mkdir(parents=True)

    (tml_dir / "ATP_Database.csv").write_text(
        "id,player,atpname,birthdate,weight,height,turnedpro,birthplace,coaches,hand,backhand,ioc\n"
        "F324,Roger Federer,Roger Federer,19810808,85,185,1998,Basel,,R,1H,SUI\n"
        "D643,Novak Djokovic,Novak Djokovic,19870522,77,188,2003,Belgrade,,R,2H,SRB\n",
        encoding="utf-8",
    )
    tml_header = (
        "tourney_id,tourney_name,surface,draw_size,tourney_level,indoor,tourney_date,match_num,"
        "winner_id,winner_seed,winner_entry,winner_name,winner_hand,winner_ht,winner_ioc,winner_age,"
        "winner_rank,winner_rank_points,loser_id,loser_seed,loser_entry,loser_name,loser_hand,"
        "loser_ht,loser_ioc,loser_age,loser_rank,loser_rank_points,score,best_of,round,minutes,"
        "w_ace,w_df,w_svpt,w_1stIn,w_1stWon,w_2ndWon,w_SvGms,w_bpSaved,w_bpFaced,"
        "l_ace,l_df,l_svpt,l_1stIn,l_1stWon,l_2ndWon,l_SvGms,l_bpSaved,l_bpFaced"
    )
    (tml_dir / "2008.csv").write_text(
        f"{tml_header}\n"
        "2008-560,US Open,Hard,128,G,O,20080825,127,F324,2,,Roger Federer,R,185,SUI,27.0,2,6000,D643,3,,Novak Djokovic,R,188,SRB,21.2,3,4500,6-3 5-7 7-5 6-2,5,SF,160,12,2,120,75,60,25,20,3,5,6,4,125,80,55,22,20,5,9\n",
        encoding="utf-8",
    )
    (tml_dir / "2019.csv").write_text(
        f"{tml_header}\n"
        "2019-540,Wimbledon,Grass,128,G,O,20190701,127,D643,1,,Novak Djokovic,R,188,SRB,32.1,1,12415,F324,2,,Roger Federer,R,185,SUI,37.9,3,6620,7-6(5) 1-6 7-6(4) 4-6 13-12(3),5,F,297,10,9,200,125,88,36,36,5,12,25,6,204,128,101,39,36,2,5\n",
        encoding="utf-8",
    )

    mcp_hdr = "match_id,Player 1,Player 2,Pl 1 hand,Pl 2 hand,Date,Tournament,Round,Time,Court,Surface,Umpire,Best of,Final TB?,Charted by"
    (mcp_dir / "charting-m-matches.csv").write_text(
        f"{mcp_hdr}\n"
        "20080906-M-US_Open-SF-Roger_Federer-Novak_Djokovic,Roger Federer,Novak Djokovic,R,R,20080906,US Open,SF,14:00,AA,Hard,Ump,5,1,Alice\n"
        "20190714-M-Wimbledon-F-Novak_Djokovic-Roger_Federer,Novak Djokovic,Roger Federer,R,R,20190714,Wimbledon,F,14:00,CC,Grass,Ump,5,1,Bob\n",
        encoding="utf-8",
    )
    pts_hdr = "match_id,Pt,Set1,Set2,Gm1,Gm2,Pts,Gm#,TbSet,Svr,1st,2nd,Notes,PtWinner"
    (mcp_dir / "charting-m-points-to-2009.csv").write_text(
        f"{pts_hdr}\n"
        "20080906-M-US_Open-SF-Roger_Federer-Novak_Djokovic,1,0,0,0,0,0-0,1,True,1,4*,,,1\n",
        encoding="utf-8",
    )
    (mcp_dir / "charting-m-points-2010s.csv").write_text(
        f"{pts_hdr}\n"
        "20190714-M-Wimbledon-F-Novak_Djokovic-Roger_Federer,1,0,0,0,0,0-0,1,True,1,6w,5b3n@,test,1\n",
        encoding="utf-8",
    )
    (mcp_dir / "charting-m-points-2020s.csv").write_text(f"{pts_hdr}\n", encoding="utf-8")
    (mcp_dir / "charting-m-stats-ServeDirection.csv").write_text(
        "match_id,player,row,deuce_wide,deuce_middle,deuce_t,ad_wide,ad_middle,ad_t\n"
        "20080906-M-US_Open-SF-Roger_Federer-Novak_Djokovic,Roger Federer,Total,1,2,3,4,5,6\n"
        "20190714-M-Wimbledon-F-Novak_Djokovic-Roger_Federer,Novak Djokovic,Total,2,3,4,5,6,7\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "data" / "tennis.duckdb"
    counts = build_database(tmp_path / "raw", db_path, years=None, tours=["ATP"])
    assert counts["tml_matches"] == 2
    assert counts["mcp_matches"] == 2
    assert counts["mcp_points"] == 2

    with duckdb.connect(str(db_path), read_only=True) as conn:
        meta = dict(conn.execute("SELECT key, value FROM ingest_metadata").fetchall())
        assert meta["years"] == "all"
        assert meta["tml_atp_years"] == "2008-2019"
        assert meta["mcp_atp_years"] == "2008-2019"
        assert meta["min_match_date"] == "2008-08-25"
        assert meta["max_match_date"] == "2019-07-01"
