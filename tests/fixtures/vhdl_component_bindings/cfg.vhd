configuration leaf_cfg of leaf_e is for rtl end for; end;
configuration top_cfg of btop is
  for str
    for w : leaf_c use entity work.leaf_e; end for;
    for g(0) for all : leaf_c use entity work.leaf_e(rtl); end for; end for;
    for g(1 to 3) for z : leaf_c use entity work.leaf_f(rtl); end for; end for;
    for m : mid_c use entity work.mid_e;
      for str for all : leaf_m use entity work.leaf_f; end for; end for;
    end for;
  end for;
end;
