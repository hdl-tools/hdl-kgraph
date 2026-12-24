-- #661: bits of a clock vector in VHDL.
library ieee;
use ieee.std_logic_1164.all;

entity vff is port (c, d : in std_logic; q : out std_logic); end entity;
architecture r of vff is begin
  process (c) begin if rising_edge(c) then q <= d; end if; end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity v_bits is port (ck : in std_logic_vector(1 downto 0); d : in std_logic; b : out std_logic); end entity;
architecture bits of v_bits is
  signal a : std_logic;
begin
  process (ck) begin if rising_edge(ck(0)) then a <= d; end if; end process;
  process (ck) begin if rising_edge(ck(1)) then b <= a; end if; end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity v_one is port (ca, d : in std_logic; b : out std_logic); end entity;
architecture one of v_one is
  signal ck : std_logic_vector(1 downto 0);
  signal a : std_logic;
begin
  ck(0) <= ca;
  ck(1) <= ca;
  process (ck) begin if rising_edge(ck(0)) then a <= d; end if; end process;
  process (ck) begin if rising_edge(ck(1)) then b <= a; end if; end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity v_loop is
  generic (N : integer := 2);
  port (ck : in std_logic_vector(N-1 downto 0); d : in std_logic; b : out std_logic);
end entity;
architecture looped of v_loop is
  signal s : std_logic_vector(N-1 downto 0);
begin
  g : for i in 0 to N-1 generate
    u : entity work.vff port map (c => ck(i), d => d, q => s(i));
  end generate;
  process (ck) begin if rising_edge(ck(0)) then b <= s(1); end if; end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity v_two is port (ca, cb, d : in std_logic; b : out std_logic); end entity;
architecture two of v_two is
  signal ck : std_logic_vector(1 downto 0);
  signal a : std_logic;
begin
  ck <= cb & ca;  -- the high one first
  process (ck) begin if rising_edge(ck(0)) then a <= d; end if; end process;
  process (ck) begin if rising_edge(ck(1)) then b <= a; end if; end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity v_gated is
  port (clk, d : in std_logic; ei : in std_logic_vector(1 downto 0); b : out std_logic);
end entity;
architecture gated of v_gated is
  signal en, gck : std_logic_vector(1 downto 0);
  signal a : std_logic;
begin
  process (clk) begin if rising_edge(clk) then en <= ei; end if; end process;
  g : for i in 0 to 1 generate
    gck(i) <= clk and en(i);
  end generate;
  process (gck) begin if rising_edge(gck(0)) then a <= d; end if; end process;
  process (gck) begin if rising_edge(gck(1)) then b <= a; end if; end process;
end architecture;
