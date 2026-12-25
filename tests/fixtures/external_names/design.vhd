-- External names (#571): down, up, from the top, into a generate statement and a
-- block, by an alias, as an actual, as a clock and as a target.
library ieee;
use ieee.std_logic_1164.all;

entity leaf is
  port (c, d : in std_logic; o : out std_logic);
end entity;

architecture rtl of leaf is
  signal q, taken : std_logic;
  signal bus4 : std_logic_vector(3 downto 0);
begin
  process (c)
  begin
    if rising_edge(c) then
      q <= d;
      bus4 <= (others => d);
      o <= taken;
    end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;

entity reader is
  port (c, i : in std_logic; r : out std_logic_vector(2 downto 0));
end entity;

architecture rtl of reader is
begin
  process (c)
  begin
    if rising_edge(c) then
      r(0) <= << signal ^.a_q : std_logic >>;
      r(1) <= <<signal .TOP.u_a.q : std_logic>>;
      r(2) <= i;
    end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;

entity top is
  port (ca, cb, d : in std_logic; q : out std_logic_vector(9 downto 0));
end entity;

architecture rtl of top is
  signal a_q, slow : std_logic;
  alias by_alias is <<signal u_a.bus4 : std_logic_vector(3 downto 0)>>;
begin
  u_a : entity work.leaf port map (c => ca, d => d, o => q(0));
  u_b : entity work.leaf port map (c => cb, d => d, o => q(1));
  u_r : entity work.reader
    port map (c => cb, i => <<signal u_a.q : std_logic>>, r => q(4 downto 2));

  g : for i in 0 to 1 generate
    signal g_q : std_logic;
  begin
    process (ca)
    begin
      if rising_edge(ca) then
        g_q <= d;
        a_q <= d;
      end if;
    end process;
  end generate;

  b : block
  begin
    process (cb)
    begin
      if rising_edge(cb) then
        q(5) <= <<signal ^.g(0).g_q : std_logic>>;
        q(6) <= by_alias(2);
      end if;
    end process;
  end block;

  process (ca)
  begin
    if rising_edge(ca) then
      <<signal u_b.taken : std_logic>> <= d;
    end if;
  end process;

  process (cb)
  begin
    if rising_edge(<<signal u_b.c : std_logic>>) then
      slow <= a_q;
    end if;
  end process;
end architecture;
