-- Registers declared in generate statements and a block (#476), as in top.sv.
library ieee;
use ieee.std_logic_1164.all;

entity leaf is
  port (ca, cb, d : in std_logic; q, r : out std_logic);
end entity;

architecture rtl of leaf is
  signal a_q : std_logic;
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= a_q; end if; end process;
  gg : if true generate
    signal a_q, b_q : std_logic;
  begin
    process (ca) begin if rising_edge(ca) then a_q <= not d; end if; end process;
    process (ca) begin if rising_edge(ca) then b_q <= d; end if; end process;
    process (cb) begin if rising_edge(cb) then r <= a_q xor b_q; end if; end process;
  end generate;
end architecture;

library ieee;
use ieee.std_logic_1164.all;

entity kinds is
  generic (P : boolean := false);
  port (ca, cb : in std_logic; d : in std_logic_vector(7 downto 0);
        q : out std_logic_vector(7 downto 0));
end entity;

architecture rtl of kinds is
begin
  arm : if P generate
    signal if_q : std_logic;
  begin
    process (ca) begin if rising_edge(ca) then if_q <= d(0); end if; end process;
    process (cb) begin if rising_edge(cb) then q(0) <= if_q; end if; end process;
  else generate
    signal else_q : std_logic;
  begin
    process (ca) begin if rising_edge(ca) then else_q <= d(1); end if; end process;
    process (cb) begin if rising_edge(cb) then q(1) <= else_q; end if; end process;
  end generate;
  lp : for i in 0 to 1 generate
    signal loop_q : std_logic;
  begin
    process (ca) begin if rising_edge(ca) then loop_q <= d(2 + i); end if; end process;
    process (cb) begin if rising_edge(cb) then q(2 + i) <= loop_q; end if; end process;
  end generate;
  cs : if true generate
    inner : block is
      signal nest_q : std_logic;
    begin
      process (ca) begin if rising_edge(ca) then nest_q <= d(4); end if; end process;
      process (cb) begin if rising_edge(cb) then q(4) <= nest_q; end if; end process;
    end block;
  end generate;
end architecture;

library ieee;
use ieee.std_logic_1164.all;

entity top is
  port (ca, cb : in std_logic; d : in std_logic_vector(7 downto 0);
        q : out std_logic_vector(7 downto 0); w : out std_logic_vector(3 downto 0));
end entity;

architecture rtl of top is
begin
  u : entity work.leaf port map (ca => ca, cb => cb, d => d(0), q => w(0), r => w(1));
  v : entity work.leaf port map (ca => ca, cb => cb, d => d(1), q => w(2), r => w(3));
  k : entity work.kinds port map (ca => ca, cb => cb, d => d, q => q);
end architecture;
