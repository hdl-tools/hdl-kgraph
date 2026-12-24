-- Inverters in registers of concurrent assignments (#606): `a`, `b` and `v` are
-- launched by ca. The tests edit the two lines `m <= ...` and `o <= ...`.
library ieee; use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, e, load : in std_logic; x : in std_logic_vector(3 downto 0);
        q : out std_logic);
end entity;
architecture r of top is
  signal a, b, m, o : std_logic;
  signal v, w, z : std_logic_vector(3 downto 0);
begin
  a <= d when rising_edge(ca);
  b <= e when rising_edge(ca);
  v <= x when rising_edge(ca);
  m <= not a when rising_edge(cb);
  o <= m when rising_edge(cb);
  q <= o;
end architecture;
