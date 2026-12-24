-- Registers declared in generate statements and a block, named in full (#476),
-- as in top.sv.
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

entity mid is
  port (ca, cb, d : in std_logic; w : out std_logic_vector(1 downto 0));
end entity;

architecture rtl of mid is
begin
  v : entity work.leaf port map (ca => ca, cb => cb, d => d, q => w(0), r => w(1));
end architecture;

library ieee;
use ieee.std_logic_1164.all;

entity top is
  port (ca, cb : in std_logic; d : in std_logic_vector(7 downto 0);
        q : out std_logic_vector(7 downto 0); w : out std_logic_vector(3 downto 0));
end entity;

architecture rtl of top is
begin
  gt : block
    signal t_q : std_logic;
  begin
    process (ca) begin if rising_edge(ca) then t_q <= d(0); end if; end process;
    process (cb) begin if rising_edge(cb) then q(0) <= t_q; end if; end process;
    nn : if true generate
      signal n_q : std_logic_vector(3 downto 0);
    begin
      process (ca) begin if rising_edge(ca) then n_q <= d(4 downto 1); end if; end process;
      process (cb) begin if rising_edge(cb) then q(1) <= n_q(0); end if; end process;
    end generate;
  end block;
  lp : for i in 0 to 1 generate
    signal l_q : std_logic;
  begin
    process (ca) begin if rising_edge(ca) then l_q <= d(i); end if; end process;
    process (cb) begin if rising_edge(cb) then q(2 + i) <= l_q; end if; end process;
  end generate;
  u : entity work.leaf port map (ca => ca, cb => cb, d => d(6), q => w(0), r => w(1));
  m : entity work.mid port map (ca => ca, cb => cb, d => d(7), w => w(3 downto 2));
end architecture;
