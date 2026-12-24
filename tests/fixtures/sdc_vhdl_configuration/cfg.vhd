configuration cfg_mid of mid_e is
  for str
    for all : leaf_c use entity work.leaf_e(rtl); end for;
  end for;
end;
configuration cfg_top of ctop is
  for str
    for all : mid_c use entity work.mid_e(str); end for;
  end for;
end;
