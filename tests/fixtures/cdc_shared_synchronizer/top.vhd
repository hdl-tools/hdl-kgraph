-- The VHDL form of top.sv (#656).
library ieee;
use ieee.std_logic_1164.all;
entity sync2 is
  port (ck, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of sync2 is
  signal m : std_logic;
begin
  process (ck) begin if rising_edge(ck) then m <= d; q <= m; end if; end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity sync1 is
  port (ck, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of sync1 is
begin
  process (ck) begin if rising_edge(ck) then q <= d; end if; end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity mid is
  port (ck, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of mid is
begin
  s : entity work.sync2 port map (ck => ck, d => d, q => q);
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, e : in std_logic; y1, y2 : out std_logic);
end entity;
architecture rtl of top is
  signal a_q, b_q, x, w1, w2 : std_logic;
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (ca) begin if rising_edge(ca) then b_q <= e; end if; end process;
  x <= b_q and e;
  u1 : entity work.sync2 port map (ck => cb, d => a_q, q => w1);
  u2 : entity work.sync2 port map (ck => cb, d => x, q => w2);
  process (cb) begin if rising_edge(cb) then y1 <= w1; end if; end process;
  y2 <= w2;
end architecture;
