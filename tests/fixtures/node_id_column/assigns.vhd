-- #489: concurrent assignments on one line, four and three.
entity t is
  port (da, db, dc, dd : in bit; w, x, y, z, k, l, m : out bit);
end entity;
architecture rtl of t is
begin
  /* größe */	w <= da; x <= db; y <= dc; z <= dd;
  k <= da; l <= db; m <= dc;
end architecture;
