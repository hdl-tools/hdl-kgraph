-- base.sv in VHDL.
library ieee;
use ieee.std_logic_1164.all;
entity m1 is
  port (ca, cb, d, s : in std_logic; q, dq : out std_logic);
end entity;
architecture rtl of m1 is
  signal a_q, div, sel : std_logic;
begin
  sel <= s;
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (ca) begin if rising_edge(ca) then div <= not div; end if; end process;
  process (div) begin if rising_edge(div) then dq <= sel and q; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= a_q; end if; end process;
end architecture;
library ieee;
use ieee.std_logic_1164.all;
entity m2 is
  port (ca, cb, d, s : in std_logic; q, dq : out std_logic);
end entity;
architecture rtl of m2 is
  signal a_q, div, sel : std_logic;
begin
  sel <= s;
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (ca) begin if rising_edge(ca) then div <= not div; end if; end process;
  process (div) begin if rising_edge(div) then dq <= sel and q; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= a_q; end if; end process;
end architecture;
library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, s : in std_logic; q, dq : out std_logic; y : out std_logic_vector(3 downto 0));
end entity;
architecture rtl of top is
  signal a_q, div, sel : std_logic;
begin
  sel <= s;
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (ca) begin if rising_edge(ca) then div <= not div; end if; end process;
  process (div) begin if rising_edge(div) then dq <= sel and q; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= a_q; end if; end process;
  u : entity work.m1 port map (ca => ca, cb => cb, d => d, s => s, q => y(0), dq => y(1));
  v : entity work.m2 port map (ca => ca, cb => cb, d => d, s => s, q => y(2), dq => y(3));
end architecture;
