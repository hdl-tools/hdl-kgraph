-- The VHDL form of top.sv (#651).
library ieee;
use ieee.std_logic_1164.all;
entity bf is
  port (i : in std_logic; o : out std_logic);
end entity;
architecture rtl of bf is
begin
  o <= i;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity mid is
  port (i : in std_logic; o : out std_logic);
end entity;
architecture rtl of mid is
begin
  b : entity work.bf port map (i => i, o => o);
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, e, f : in std_logic; q, z : out std_logic);
end entity;
architecture rtl of top is
  signal a_q, r_q, rst_b, x, w : std_logic;
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then r_q <= d; end if; end process;
  x <= a_q and e;
  u1 : entity work.bf port map (i => r_q, o => rst_b);
  u2 : entity work.bf port map (i => x, o => w);
  process (cb, rst_b) begin
    if rst_b = '0' then z <= '0'; elsif rising_edge(cb) then z <= e; end if;
  end process;
  process (cb) begin if rising_edge(cb) then q <= w; end if; end process;
end architecture;
