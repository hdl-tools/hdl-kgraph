-- #477: an instance u in two entities, on different clock pairs.
library ieee;
use ieee.std_logic_1164.all;

entity leaf is
  port (ca, cb, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of leaf is
  signal a_q : std_logic;
begin
  process (ca) begin
    if rising_edge(ca) then a_q <= d; end if;
  end process;
  process (cb) begin
    if rising_edge(cb) then q <= a_q; end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity m1 is
  port (ca, cb, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of m1 is
begin
  u : entity work.leaf port map (ca => ca, cb => cb, d => d, q => q);
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity m2 is
  port (ca, cb, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of m2 is
begin
  u : entity work.leaf port map (ca => ca, cb => cb, d => d, q => q);
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, cc, cd, d1, d2 : in std_logic; q1, q2 : out std_logic);
end entity;
architecture rtl of top is
begin
  x : entity work.m1 port map (ca => ca, cb => cb, d => d1, q => q1);
  y : entity work.m2 port map (ca => cc, cb => cd, d => d2, q => q2);
end architecture;
