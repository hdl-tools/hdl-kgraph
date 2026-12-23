-- The black box u_bb is in the architecture's own scope.
library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d : in std_logic; q, y : out std_logic);
end entity;
architecture rtl of top is
  component BBCell
    port (A : in std_logic; Y : out std_logic);
  end component;
  signal a, s : std_logic;
begin
  process (ca) begin
    if rising_edge(ca) then a <= d; end if;
  end process;
  process (cb) begin
    if rising_edge(cb) then s <= a; end if;
  end process;
  q <= s;
  u_bb : BBCell port map (A => a, Y => y);
end architecture;
